"""Audit 2026-12-02 16:20 conv 115 (rule 216): alert 31 stored «North Rhine-Westphalia» as area with no city and found 0;
alert 33 lost the 1000 budget and the Meld need."""

from __future__ import annotations

from decimal import Decimal

from home.alerts import alert_from_wanted, state_city
from home.models import HomeAlert, HomeListing
from outreach import agent
from outreach.models import OutreachConversation
from tests.test_outreach_agent import AgentTestCase


class Audit20261202StateAlertTests(AgentTestCase):
    def wanted(self, **fields) -> HomeListing:
        listing = self.listing(kind="wanted", price_amount=None, price_max=None)
        HomeListing.objects.filter(pk=listing.pk).update(country="DE", **fields)
        return HomeListing.objects.get(pk=listing.pk)

    def test_a_state_is_never_an_alert_area(self) -> None:
        self.assertEqual(state_city("North Rhine-Westphalia"), "Cologne")
        self.assertEqual(state_city("نوردراین‌وستفالن"), "Cologne")
        fields = alert_from_wanted(self.wanted(city="", area="North Rhine-Westphalia", registration="yes"), "", telegram_id=1)
        self.assertEqual((fields["city"], fields["area"]), ("Cologne", ""))
        self.assertTrue(fields["needs_registration"])

    def test_a_known_budget_and_meld_need_survive_a_rewrite(self) -> None:
        wanted = self.wanted(city="Cologne", area="", registration="unknown", property_type="apartment")
        self.say("سلام")
        conversation = OutreachConversation.objects.get()
        HomeAlert.objects.create(**{**alert_from_wanted(wanted, "Cologne", telegram_id=conversation.telegram_user_id), "max_price": Decimal("1000"), "needs_registration": True})
        alert, _count = agent._seeker_alert(conversation, [wanted], None)
        alert.refresh_from_db()
        self.assertEqual(alert.max_price, Decimal("1000"))
        self.assertTrue(alert.needs_registration)
