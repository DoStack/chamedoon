"""Audit 2026-12-02 06:10 #763: a 3-bed «لوهيدمال ٦ دقيقه پياده» (Burnaby) with no area went out as «تو ونکوور»."""

from __future__ import annotations

from home.models import HomeListing, HomePost
from outreach import housing
from outreach.models import OutreachKind, OutreachMessage
from tests.test_outreach_agent import AgentTestCase

P176820 = "آپارتمان ٣ خوابه طبقه ١٥\nلوهيدمال ٦ دقيقه پياده\nفروشگاه ايراني ٣ دقيقه\n٣٥٥٠ بدون مبل / ٣٦٥٠ با مبل، از اول ژانويه"


class Audit20261202LandmarkTownTests(AgentTestCase):
    def text_for(self, post: str, area: str = "") -> str:
        HomePost.objects.filter(pk=self.ad.post_id).update(text=post)
        HomeListing.objects.filter(pk=self.ad.pk).update(country="CA", city="Vancouver", area=area, home_area=None)
        listing = HomeListing.objects.select_related("post").get(pk=self.ad.pk)
        message = OutreachMessage(kind=OutreachKind.P1, listing=listing, country="CA", city="Vancouver", text="x")
        return housing.named_town(message, "آگهی ۳ خوابه‌تون تو ونکوور رو", "Vancouver")

    def test_763_a_landmark_of_another_town_is_named_never_the_group_city(self) -> None:
        text = self.text_for(P176820)
        self.assertIn("نزدیک لوهید مال", text)
        self.assertNotIn("ونکوور", text)

    def test_other_landmarks(self) -> None:
        self.assertIn("نزدیک متروتان", self.text_for("اتاق نزدیک Metrotown، ۹۰۰ دلار"))
        self.assertIn("نزدیک لانزدیل", self.text_for("سوئیت یک خوابه Lonsdale"))

    def test_no_place_word_keeps_the_city(self) -> None:
        self.assertIn("تو ونکوور", self.text_for("آپارتمان دو خوابه، ۲۸۰۰ دلار، از اول ژانویه"))
