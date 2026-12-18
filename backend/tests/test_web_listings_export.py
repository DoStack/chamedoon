"""Listings export for the site build: privacy, states, token lock."""

from __future__ import annotations

import json
from datetime import timedelta

from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from tests.test_web_stats import Base, SECRET_TEXT, listing

TOKEN = "t" * 40
BANNED = ("landlord_handle", "4165550199", "t.me", "@")


@override_settings(PUBLIC_STATS_TOKEN=TOKEN)
class ListingsExportTests(Base):
    def get(self, token: str | None = TOKEN):
        headers = {"HTTP_X_STATS_TOKEN": token} if token is not None else {}
        return self.client.get("/api/v1/public/listings/", **headers)

    def test_token_required_and_private(self) -> None:
        self.assertEqual(self.get(token=None).status_code, 403)
        self.assertEqual(self.get(token="wrong").status_code, 403)
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertIn("noindex", response["X-Robots-Tag"])

    @override_settings(PUBLIC_STATS_TOKEN="")
    def test_closed_without_configured_token(self) -> None:
        self.assertEqual(self.get(token="").status_code, 403)

    def test_active_listing_exported_without_contact(self) -> None:
        item = listing(self.source, f"اتاق مبله {SECRET_TEXT}", area="North York")
        item.summary_fa = f"اتاق مبله در نورث یورک. تماس @landlord_handle {SECRET_TEXT}"
        item.summary_en = "Furnished room, call 416 555 0199"
        item.save()
        cache.clear()
        body = self.get().json()
        rows = [row for row in body["housing"] if row["id"] == item.pk]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["state"], "active")
        self.assertEqual(row["metro"], "toronto")
        raw = json.dumps(body, ensure_ascii=False)
        for banned in BANNED:
            self.assertNotIn(banned, raw)
        self.assertNotIn("post", row)
        self.assertNotIn("contact_telegram", row)

    def test_expired_listing_stays_as_closed(self) -> None:
        item = listing(self.source, "اتاق")
        item.status = "expired"
        item.save()
        cache.clear()
        rows = {row["id"]: row for row in self.get().json()["housing"]}
        self.assertEqual(rows[item.pk]["state"], "closed")

    def test_removed_and_wanted_not_exported(self) -> None:
        gone = listing(self.source, "اتاق")
        gone.status = "removed"
        gone.save()
        wanted = listing(self.source, "دنبال اتاق", kind="wanted")
        cache.clear()
        ids = {row["id"] for row in self.get().json()["housing"]}
        self.assertNotIn(gone.pk, ids)
        self.assertNotIn(wanted.pk, ids)

    def test_old_closed_listing_dropped_after_a_year(self) -> None:
        from home.models import HomeListing

        item = listing(self.source, "اتاق")
        HomeListing.objects.filter(pk=item.pk).update(status="expired", updated_at=timezone.now() - timedelta(days=400))
        cache.clear()
        self.assertNotIn(item.pk, {row["id"] for row in self.get().json()["housing"]})
