"""Mohammad's override for #750 (2026-12-01): a row flagged hold_on_few_fits sends S2 on 0 fits and S1 on 3 or more,
and is HELD for a person on 1 or 2."""

from __future__ import annotations

from unittest.mock import patch

from django.utils import timezone

from outreach.models import OutreachKind, OutreachMessage, OutreachStatus
from outreach.services import claim_next_message
from tests.test_outreach_housing import HousingOutreachTestCase, berlin_noon


class Audit20261201FewFitsHoldTests(HousingOutreachTestCase):
    def row(self, **extra) -> OutreachMessage:
        wanted = self.listing(kind="wanted", price_amount=None, price_max=800)
        return OutreachMessage.objects.create(
            kind=OutreachKind.S2, variant="h", recipient_username="haaaniikh", listing=wanted, country="DE", city="Berlin",
            text="x", token="ff00ff00ff00ff00", status=OutreachStatus.QUEUED, source_at=timezone.now(), extra=extra,
        )

    def claim(self, fits: int):
        with patch("outreach.housing.fit_count", return_value=fits):
            return claim_next_message(berlin_noon())

    def test_750_one_or_two_fits_hold_the_row(self) -> None:
        row = self.row(hold_on_few_fits=True)
        claimed, _reason = self.claim(1)
        self.assertIsNone(claimed)
        row.refresh_from_db()
        self.assertEqual((row.status, row.error_code), (OutreachStatus.HELD, "few_fits"))

    def test_zero_fits_goes_on(self) -> None:
        row = self.row(hold_on_few_fits=True)
        claimed, _reason = self.claim(0)
        self.assertEqual(claimed.pk if claimed else None, row.pk)

    def test_a_row_without_the_flag_is_never_held_for_few_fits(self) -> None:
        row = self.row()
        claimed, _reason = self.claim(2)
        self.assertEqual(claimed.pk if claimed else None, row.pk)
