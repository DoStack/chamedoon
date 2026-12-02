"""Audit 2026-12-02 11:15: #764 «دنبال ملد بدون سکونت» is not housing; conv 46 T708 «خیر» to a P5 «هنوز موجوده؟» was
read as thanks (rule 215)."""

from __future__ import annotations

from django.utils import timezone

from home.models import HomeListing, HomePost, ListingStatus
from outreach import kindcheck
from outreach.models import OutreachConversation, OutreachKind, OutreachMessage, OutreachStatus
from tests.test_outreach_agent import AgentTestCase
from tests.test_outreach_v2 import V2Case

P177252 = "دنبال ملد بدون سکونت هستم برلین میته"


class Audit20261202RegistrationKindCheckTests(AgentTestCase):
    def test_764_meld_without_living_is_not_housing(self) -> None:
        HomePost.objects.filter(pk=self.ad.post_id).update(text=P177252)
        HomeListing.objects.filter(pk=self.ad.pk).update(kind="wanted", property_type="other", price_amount=None, price_max=None, area="", rooms=None, flags={})
        message = OutreachMessage(kind=OutreachKind.S1B, listing=HomeListing.objects.select_related("post").get(pk=self.ad.pk), text="x")
        self.assertTrue(kindcheck.not_housing(message))


class Audit20261202BareNoTests(V2Case):
    def p5(self) -> OutreachMessage:
        conversation = OutreachConversation.objects.get()
        return OutreachMessage.objects.create(
            kind=OutreachKind.P5, variant="b", recipient_username="sara_b", recipient_telegram_id=conversation.telegram_user_id, listing=self.ad,
            conversation=conversation, account=self.account, country="DE", city="Berlin", token="cd00cd00cd00cd00", status=OutreachStatus.SENT,
            sent_at=timezone.now(), text="سلام، آگهی استودیو‌تون تو برلین رو تو چمدون داریم و تا چند روز دیگه منقضی می‌شه. هنوز موجوده؟",
        )

    def test_t708_kheir_after_still_there_closes_the_flat(self) -> None:
        self.reply("سلام", intent="hello")
        self.p5()
        text = self.reply("خیر", intent="thanks")
        self.assertIsNotNone(text)
        self.assertIn("دیگه تو چمدون نشون داده نمی‌شه", text)
        self.assertNotIn("https://", text)
        self.assertNotIn("خواهش", text)
        self.ad.refresh_from_db()
        self.assertEqual(self.ad.status, ListingStatus.RENTED)

    def test_a_bare_no_is_never_a_thanks_after_another_question(self) -> None:
        self.reply("سلام", intent="hello")
        conversation = OutreachConversation.objects.get()
        conversation.turns.create(direction="out", text="آگهی‌تون رو دیدید؟", status="done")
        text = self.reply("نه", intent="thanks")
        self.assertIsNone(text)
        self.ad.refresh_from_db()
        self.assertNotEqual(self.ad.status, ListingStatus.RENTED)
