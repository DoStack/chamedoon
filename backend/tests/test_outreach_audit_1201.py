"""Audit 2026-12-01 07:20 UTC: a queued row whose text an audit replaced goes word for word."""

from __future__ import annotations

from django.utils import timezone

from outreach.models import OutreachKind, OutreachMessage, OutreachStatus
from outreach.services import current_text
from tests.test_outreach_housing import HousingOutreachTestCase

T742 = (
    "سلام مانا جان، آگهی آپارتمان ۲ خوابه‌تون تو لاسال رو تو اپ چمدون گذاشتیم، فقط عکس نداره؛ آگهی‌های عکس‌دار معمولاً خیلی بیشتر پیام می‌گیرن.\n"
    "از تیم چمدونم. اگه چند تا عکس همین‌جا بفرستید، خودم اضافه می‌کنم."
)


class Audit20261201TextLockTests(HousingOutreachTestCase):
    def row(self, **extra) -> OutreachMessage:
        listing = self.listing()
        return OutreachMessage.objects.create(
            kind=OutreachKind.P1, variant="photo", recipient_username="manahakimi", listing=listing, country=listing.country,
            city=listing.city, text=T742, token="cc00cc00cc00cc00", status=OutreachStatus.QUEUED, extra=extra,
        )

    def test_742_a_locked_text_is_never_re_rendered(self) -> None:
        self.assertEqual(current_text(self.row(text_locked=True), timezone.now()), T742)

    def test_an_unlocked_row_is_re_rendered_as_before(self) -> None:
        self.assertNotEqual(current_text(self.row(), timezone.now()), T742)


from outreach import agent  # noqa: E402
from tests.test_outreach_agent import AgentTestCase, model_says  # noqa: E402


class Audit20261201GreetingTests(AgentTestCase):
    """Rule 199, repeated five times on 11-30 (T645, T652, T659, T661, T665): a «سلام» is returned on line 1."""

    def test_t660_salam_gets_salam_back_once(self) -> None:
        self.say("سلام \nبله موجوده")
        with model_says(intent="available", listing="L1"):
            first = self.answer(with_intro=True)
        self.assertTrue(first["text"].startswith("سلام، "), first["text"])
        agent.reply_sent(first["turn_id"], ok=True, telegram_message_id=700)
        with model_says(intent="available", listing="L1"):
            more = agent.next_reply("niloofar")
        if more:
            self.assertFalse(more["text"].startswith("سلام"), more["text"])

    def test_t651_dorud_gets_dorud_back(self) -> None:
        self.say("درود بر شما\nبله هنوز موجوده")
        with model_says(intent="available", listing="L1"):
            first = self.answer(with_intro=True)
        self.assertTrue(first["text"].startswith("درود بر شما، "), first["text"])

    def test_no_greeting_in_no_greeting_out(self) -> None:
        self.say("بله موجوده")
        with model_says(intent="available", listing="L1"):
            first = self.answer(with_intro=True)
        self.assertFalse(first["text"].startswith(("سلام", "درود")), first["text"])

    def test_the_lead_words(self) -> None:
        self.assertEqual(agent.greeting_lead("Salam azizam"), "سلام، ")
        self.assertEqual(agent.greeting_lead("سلاماتی"), "")
        self.assertEqual(agent.greeting_lead("history"), "")
