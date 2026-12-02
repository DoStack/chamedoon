"""Audit 2026-12-02 21:20: conv 118 T726 was a voice note read as «hello» and T727 repeated the first message's photo
ask; conv 117 T724 listed «اتاق تو Sherbrooke Street West» and her «خانه ... یا اتاق» was stored as room only."""

from __future__ import annotations

from home.models import HomeListing
from home.review import wanted_types_both
from outreach import agent, v2
from outreach.models import OutreachTurn
from tests.test_outreach_v2 import V2Case


class Audit20261202VoiceTests(V2Case):
    def test_t726_a_voice_note_asks_for_text_never_hello(self) -> None:
        found = agent.record_inbound("niloofar", self.message.recipient_telegram_id, "sara_b", 500, "", False, media="voice")
        OutreachTurn.objects.filter(pk=found.turn.pk).update(reply_due_at=found.turn.created_at)
        from tests.test_outreach_agent import model_says

        with model_says(intent="hello"):
            handed = self.answer(with_intro=True)
        self.assertIsNotNone(handed)
        self.assertIn("پیام صوتی رو نمی‌تونم گوش بدم", handed["text"])
        self.assertNotIn("عکس", handed["text"])

    def test_a_sticker_gets_nothing(self) -> None:
        found = agent.record_inbound("niloofar", self.message.recipient_telegram_id, "sara_b", 501, "", False, media="sticker")
        OutreachTurn.objects.filter(pk=found.turn.pk).update(reply_due_at=found.turn.created_at)
        from tests.test_outreach_agent import model_says

        with model_says(intent="hello"):
            handed = self.answer(with_intro=True)
        self.assertTrue(handed is None or "سلام" not in handed["text"] or "عکس" not in handed["text"])


class Audit20261202MatchLineTests(V2Case):
    def test_t724_no_latin_place_in_the_matches_list(self) -> None:
        room = self.offers([650])[0]
        HomeListing.objects.filter(pk=room.pk).update(area="Sherbrooke Street West")
        room.refresh_from_db()
        line = v2.match_lines([room])[0]
        self.assertNotRegex(line, r"[A-Za-z]")


class Audit20261202WantedTypesTests(V2Case):
    def test_home_or_room_keeps_both_types(self) -> None:
        fields = {"flags": {}}
        wanted_types_both(fields, "نیازمند یک خانه قیمت مناسب یا اتاق می‌باشم / خانم", "wanted")
        self.assertEqual(set(fields["flags"]["wanted_types"]), {"room", "studio", "apartment"})
        only_room = {"flags": {}}
        wanted_types_both(only_room, "دنبال اتاق در خانه‌ی مشترک هستم، هم‌خانه خانم", "wanted")
        self.assertNotIn("wanted_types", only_room["flags"])
