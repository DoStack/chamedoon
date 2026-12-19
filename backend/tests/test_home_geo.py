"""Exact pins (home.geo): only a street with its number or a full Canadian postcode gives one, and nothing else shows."""

from __future__ import annotations

import io
from decimal import Decimal
from unittest.mock import patch

from django.core.management import call_command
from django.test import SimpleTestCase

from home import deeplink, geo
from home.botv2 import card_keyboard
from home.models import HomeArea, HomeListing
from tests.test_home_api import ApiCase


def house(lat: float, lng: float, number: str, street: str) -> dict:
    return {"geometry": {"coordinates": [lng, lat]}, "properties": {"type": "house", "housenumber": number, "street": street}}


class FindTests(SimpleTestCase):
    def found(self, text: str, country: str = "CA") -> list[tuple[str, str, str, str]]:
        return [(item.kind, item.number, item.street, item.postcode) for item in geo.find(text, country)]

    def test_canadian_streets_with_numbers(self) -> None:
        for text, number, street in (
            ("Unit at 6550 Sherbrooke Street West, NDG", "6550", "Sherbrooke Street West"),
            ("1 Silver Aspen Drive Thornhill", "1", "Silver Aspen Drive"),
            ("آدرس: 300 front st w", "300", "front st w"),
            ("6925 rue Notre-Dame, Brossard", "6925", "rue Notre-Dame"),
            ("3505 av. Papineau", "3505", "av Papineau"),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.found(text)[0][:3], ("house", number, street))

    def test_full_postcode_counts_and_comes_after_a_street(self) -> None:
        self.assertEqual(self.found("North York M2M2R8"), [("postcode", "", "", "M2M 2R8")])
        self.assertEqual([kind for kind, *_ in self.found("721 Anskar Court, V3J 0L4")], ["house", "postcode"])

    def test_vague_places_and_other_places_give_nothing(self) -> None:
        for text in (
            "North York, near Yonge and Finch",
            "2 bedroom apartment on Main St",
            "5 min walk to 300 Front St",
            "نزدیک 1200 Bay Street",
            "Brossard, J4Z",  # half a postcode
            "1850 per month, Downtown",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.found(text), [])

    def test_german_street_with_number_only(self) -> None:
        self.assertEqual(self.found("Adalbertstraße 10, 10179 Berlin", "DE")[0][:3], ("house", "10", "Adalbertstraße"))
        self.assertEqual(self.found("Karl-Marx-Str. 5", "DE")[0][1], "5")
        self.assertEqual(self.found("10179 Berlin Mitte", "DE"), [])
        self.assertEqual(self.found("Neukölln, Sonnenallee", "DE"), [])


class GeoListingTests(ApiCase):
    def setUp(self) -> None:
        super().setUp()
        for canonical, fa, lat, lng in (("downtown", "داون‌تاون", "43.65", "-79.38"), ("north york", "نورث یورک", "43.77", "-79.41")):
            HomeArea.objects.update_or_create(country="CA", city="Toronto", canonical=canonical, defaults={"fa": fa, "lat": Decimal(lat), "lng": Decimal(lng)})

    def pinned(self, area: str, features: list[dict], codes: dict | None = None) -> HomeListing:
        self.number = getattr(self, "number", 0) + 1
        listing = self.listing(self.number, area=area)
        with patch.object(geo, "photon", return_value=features) as photon, patch.object(geo, "postcode_points", return_value=codes or {}):
            out = geo.locate_pending()
        self.assertEqual(out["checked"], 1)
        self.photon_calls = photon.call_count
        listing.refresh_from_db()
        return listing

    def test_house_pin_needs_the_same_number_and_street_inside_the_metro(self) -> None:
        listing = self.pinned("300 Front Street West", [house(43.6441, -79.3894, "300", "Front Street West")])
        self.assertEqual((listing.geo_precision, float(listing.geo_lat), float(listing.geo_lng)), ("house", 43.6441, -79.3894))
        self.assertEqual(listing.geo_text, "300 Front Street West")

    def test_wrong_number_street_or_city_is_no_pin(self) -> None:
        for features in (
            [house(43.6441, -79.3894, "30", "Front Street West")],
            [house(43.6441, -79.3894, "300", "King Street West")],
            [house(45.50, -73.57, "300", "Front Street West")],  # Montreal
            [{"geometry": {"coordinates": [-79.38, 43.64]}, "properties": {"type": "street", "name": "Front Street West"}}],
        ):
            with self.subTest(features=features):
                HomeListing.objects.all().delete()
                listing = self.pinned("300 Front Street West", features)
                self.assertEqual((listing.geo_precision, listing.geo_lat), ("", None))
                self.assertIsNotNone(listing.geo_checked_at)

    def test_postcode_pin_and_no_lookup_without_an_exact_place(self) -> None:
        listing = self.pinned("North York M2M 1N9", [], {"M2M 1N9": (43.7935, -79.4288)})
        self.assertEqual((listing.geo_precision, float(listing.geo_lat)), ("postcode", 43.7935))
        HomeListing.objects.all().delete()
        listing = self.pinned("North York", [])
        self.assertEqual((self.photon_calls, listing.geo_precision), (0, ""))

    def test_a_failed_lookup_is_tried_again(self) -> None:
        listing = self.listing(area="300 Front Street West")
        with patch.object(geo, "photon", side_effect=OSError("down")), patch.object(geo, "postcode_points", return_value={}):
            out = geo.locate_pending()
        self.assertEqual((out["checked"], out["failed"]), (0, 1))
        listing.refresh_from_db()
        self.assertIsNone(listing.geo_checked_at)

    def test_command_backfills_until_done(self) -> None:
        self.listing(1, area="300 Front Street West")
        stdout = io.StringIO()
        with patch.object(geo, "photon", return_value=[house(43.6441, -79.3894, "300", "Front Street West")]), patch.object(geo, "postcode_points", return_value={}):
            call_command("home_geo", "--backfill", "--limit", "1", stdout=stdout)
        self.assertIn('"pinned": 1', stdout.getvalue())
        self.assertIn('"left": 0', stdout.getvalue())

    def test_detail_has_a_pin_only_when_exact_and_the_bot_button_follows_it(self) -> None:
        exact = self.pinned("300 Front Street West", [house(43.6441, -79.3894, "300", "Front Street West")])
        body = self.client.get(f"/api/v1/public/listings/{exact.pk}/").json()
        self.assertEqual(body["pin"], {"lat": 43.6441, "lng": -79.3894, "precision": "house"})
        buttons = [button for row in card_keyboard(exact, saved=False) for button in row]
        link = next(button["url"] for button in buttons if button["text"] == "📍 روی نقشه")
        self.assertIn(f"startapp=home_ca_toronto_l{exact.pk}_map_src-bot-map", link)

        vague = self.pinned("North York", [])
        self.assertIsNone(self.client.get(f"/api/v1/public/listings/{vague.pk}/").json()["pin"])
        texts = [button["text"] for row in card_keyboard(vague, saved=False) for button in row]
        self.assertNotIn("📍 روی نقشه", texts)
        self.assertFalse(any("نقشه" in text for text in texts))

    def test_map_link_resolves_to_the_listing_with_its_map(self) -> None:
        listing = self.listing()
        value = deeplink.build("CA", "Toronto", listing=listing.pk, map=True, source="bot-map")
        body = self.client.get("/api/v1/public/deeplink/", {"startapp": value}).json()
        self.assertEqual((body["kind"], body["listing_id"], body["map"], body["src"]), ("listing", listing.pk, True, "bot-map"))
        plain = self.client.get("/api/v1/public/deeplink/", {"startapp": f"home_ca_toronto_l{listing.pk}"}).json()
        self.assertFalse(plain["map"])
