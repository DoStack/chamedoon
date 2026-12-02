"""Audit 2026-12-02 02:10 #756: «۱ بازدید ... ۱ نفر» went into a P3 (rule 23), «این هفته» had a known end (rule 20), and
the ad link was already in the chat (rule 44)."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

from django.utils import timezone

from outreach import followups
from outreach.models import OutreachConversation, OutreachKind, OutreachMessage, OutreachStatus, OutreachTurn
from outreach.services import current_text
from tests.test_outreach_agent import AgentTestCase

URL = "https://t.me/chamedoon_home_bot?startapp=home_de_berlin_l{pk}_src-o-aa"


class Audit20261202P3Tests(AgentTestCase):
    def p3(self, **extra) -> OutreachMessage:
        conversation = OutreachConversation.objects.create(telegram_user_id=777, username="sydahmadbln", account=self.account, first_message=self.message)
        return OutreachMessage.objects.create(
            kind=OutreachKind.P3, variant="a", recipient_username="sydahmadbln", recipient_telegram_id=777, listing=self.ad, conversation=conversation,
            account=self.account, country="DE", city="Berlin", token="ab00ab00ab00ab00", status=OutreachStatus.QUEUED,
            text=f"آگهی‌تون این هفته ۱ بازدید داشت و ۱ نفر اطلاعات تماستون رو گرفتن: {URL.format(pk=self.ad.pk)}", extra=extra,
        )

    def test_756_numbers_under_three_are_never_written(self) -> None:
        row = self.p3()
        with patch("outreach.followups._p3_numbers", return_value={"views": 1, "saves": 0, "contacts": 1}):
            text = followups.p3_render(row, timezone.now())
        self.assertNotIn("۱", text)
        self.assertNotIn("https://", text)
        self.assertTrue(text.startswith("سلام وقت بخیر، آگهی"), text)
        self.assertIn("برای تماس سراغش اومدن", text)
        self.assertTrue(text.endswith("هنوز موجوده؟"))

    def test_real_numbers_stay_and_a_link_already_sent_is_left_out(self) -> None:
        row = self.p3()
        with patch("outreach.followups._p3_numbers", return_value={"views": 7, "saves": 0, "contacts": 3}):
            self.assertIn("https://", followups.p3_render(row, timezone.now()))
            OutreachTurn.objects.create(conversation=row.conversation, direction="out", text=f"اینم لینکش: {URL.format(pk=self.ad.pk).replace('-aa', '-bb')}", status="done")
            text = followups.p3_render(row, timezone.now())
        self.assertIn("۷ بازدید", text)
        self.assertNotIn("https://", text)

    def test_a_locked_text_with_an_end_switches_to_its_second_text(self) -> None:
        now = timezone.now()
        row = self.p3(text_locked=True, locked_until=(now + timedelta(hours=1)).isoformat(), text_after="دوم")
        row.text = "اول"
        self.assertEqual(current_text(row, now), "اول")
        self.assertEqual(current_text(row, now + timedelta(hours=2)), "دوم")
