"""Audit 2026-12-02 17:20 (rule 217): #771-#773 greeted «سلام Mary/Paria/Amir جان»; no Latin letter goes into a first
message."""

from __future__ import annotations

from django.utils import timezone

from outreach import templates
from outreach.models import OutreachKind, OutreachMessage, OutreachStatus
from outreach.services import claim_next_message, latin_outside_links
from tests.test_outreach_agent import AgentTestCase


class Audit20261202LatinNameTests(AgentTestCase):
    def test_771_773_latin_names_are_spelled_in_persian(self) -> None:
        self.assertEqual(templates.hello("Mary"), "سلام مری جان،")
        self.assertEqual(templates.hello("Paria"), "سلام پریا جان،")
        self.assertEqual(templates.hello("Amir"), "سلام امیر جان،")
        self.assertEqual(templates.hello("Zqxv"), "سلام وقت بخیر،")
        self.assertEqual(templates.hello("مهشید"), "سلام مهشید جان،")

    def test_latin_outside_links_only(self) -> None:
        self.assertFalse(latin_outside_links("آگهی‌تون: https://t.me/chamedoon_home_bot?startapp=x و @chamedoon_home_bot"))
        self.assertTrue(latin_outside_links("سلام Mary جان، آگهی‌تون"))

    def test_a_first_message_with_latin_text_is_held_at_claim(self) -> None:
        listing = self.listing()
        row = OutreachMessage.objects.create(
            kind=OutreachKind.P1, variant="photo", recipient_username="mryrz2", listing=listing, country=listing.country, city=listing.city,
            text="سلام Mary جان، آگهی اتاق‌تون رو تو اپ چمدون گذاشتیم.", token="ad00ad00ad00ad00", status=OutreachStatus.QUEUED,
            source_at=timezone.now(), extra={"text_locked": True},
        )
        claim_next_message(timezone.now(), human=True)
        row.refresh_from_db()
        self.assertEqual((row.status, row.error_code), (OutreachStatus.HELD, "latin_text"))
