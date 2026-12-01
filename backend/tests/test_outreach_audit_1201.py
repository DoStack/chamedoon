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
