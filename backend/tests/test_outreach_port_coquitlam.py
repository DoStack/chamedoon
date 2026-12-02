"""Audit 2026-12-02 05:10 #762 (rule 213): «در پورت کوکیتلام» rendered «تو کوکیتلام»; a town name is matched whole,
longest first."""

from __future__ import annotations

from home.models import HomeArea, HomeListing, HomePost
from outreach import housing
from outreach.models import OutreachKind, OutreachMessage
from tests.test_outreach_agent import AgentTestCase


class Audit20261202PortCoquitlamTests(AgentTestCase):
    def setUp(self) -> None:
        super().setUp()
        area, _ = HomeArea.objects.get_or_create(country="CA", city="Vancouver", canonical="port coquitlam", defaults={"fa": "پورت کوکیتلام", "aliases": ""})
        HomePost.objects.filter(pk=self.ad.post_id).update(text="سلام، دنبال خونه ۲ خوابه برای خانواده ۴ نفره در پورت کوکیتلام هستیم")
        HomeListing.objects.filter(pk=self.ad.pk).update(country="CA", city="Vancouver", area="Port Coquitlam", home_area=area)
        self.ad = HomeListing.objects.select_related("post", "home_area").get(pk=self.ad.pk)

    def test_762_the_post_town_is_port_coquitlam(self) -> None:
        self.assertNotEqual(housing.post_town(self.ad), "کوکیتلام")
        self.assertEqual(housing.town_of(self.ad), "پورت کوکیتلام")

    def test_the_s1b_and_p1_town_lines_say_port_coquitlam(self) -> None:
        for kind, line in ((OutreachKind.S1B, "دیدم تو ونکوور دنبال خونه‌اید؛"), (OutreachKind.P1, "آگهی اتاق‌تون تو ونکوور رو")):
            message = OutreachMessage(kind=kind, listing=self.ad, country="CA", city="Vancouver", text="x")
            text = housing.named_town(message, line, "Vancouver")
            self.assertIn("تو پورت کوکیتلام", text, kind)
            self.assertNotIn("تو کوکیتلام", text, kind)
