"""Audit 2026-12-02 03:15 #757: «Bayview & 16 th» in the Toronto group is Richmond Hill (the same poster's 6540 says so);
the text said «تو تورنتو» (rules 42, 49)."""

from __future__ import annotations

from django.utils import timezone

from home.models import HomeArea, HomeListing, HomePost
from outreach import housing
from outreach.models import OutreachKind, OutreachMessage, OutreachStatus
from outreach.services import claim_next_message
from tests.test_outreach_agent import AgentTestCase


class Audit20261202IntersectionTownTests(AgentTestCase):
    def setUp(self) -> None:
        super().setUp()
        HomePost.objects.filter(pk=self.ad.post_id).update(author_id=4242, text="اتاق برای آقا، از اول ژانویه\nBayview & 16 th")
        HomeListing.objects.filter(pk=self.ad.pk).update(country="CA", city="Toronto", area="Bayview & 16 th", home_area=None)
        self.ad.refresh_from_db()

    def earlier(self, area: str, city: str) -> HomeListing:
        old = self.listing()
        HomePost.objects.filter(pk=old.post_id).update(author_id=4242)
        HomeListing.objects.filter(pk=old.pk).update(country="CA", city=city, area=area)
        return old

    def row(self) -> OutreachMessage:
        return OutreachMessage.objects.create(
            kind=OutreachKind.P1, variant="photo", recipient_username="rentalplace", listing=self.ad, country="CA", city="Toronto",
            text="x", token="ac00ac00ac00ac00", status=OutreachStatus.QUEUED, source_at=timezone.now(),
        )

    def test_757_the_same_posters_earlier_listing_names_the_town(self) -> None:
        self.earlier("Bayview & 16th", "Richmond Hill")
        self.assertTrue(housing.intersection_only(self.ad))
        self.assertEqual(housing.poster_town(self.ad), "ریچموند هیل")
        text = housing.named_town(self.row(), "آگهی اتاق‌تون تو تورنتو رو", "Toronto")
        self.assertIn("ریچموند هیل", text)
        self.assertNotIn("تورنتو", text)

    def test_an_intersection_we_cannot_place_is_held(self) -> None:
        row = self.row()
        self.assertTrue(housing.town_unresolved(row))
        claim_next_message(timezone.now(), human=True)
        row.refresh_from_db()
        self.assertEqual((row.status, row.error_code), (OutreachStatus.HELD, "town_unresolved"))

    def test_a_resolved_area_is_left_alone(self) -> None:
        area = HomeArea.objects.create(country="CA", city="Toronto", canonical="north-york-test", fa="", aliases="")
        HomeListing.objects.filter(pk=self.ad.pk).update(home_area=area)
        self.ad.refresh_from_db()
        self.assertFalse(housing.intersection_only(self.ad))
        self.assertFalse(housing.town_unresolved(self.row()))
