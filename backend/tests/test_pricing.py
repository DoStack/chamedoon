from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone as dt_timezone

from django.test import SimpleTestCase

from home import pricing
from home.models import HomeListing, HomePost, HomeSettings
from home.pricing import Pools, Row, calibrate, estimate, evaluate, monthly, rooms_bucket, weighted_quantile
from home.public import public_card
from home_api.serializers import PublicCardSerializer
from tests.test_home_api import ApiCase

NOW = datetime(2026, 12, 1, tzinfo=dt_timezone.utc)


def row(i: int, price: float, *, days: float = 5, metro: int = 1, type: str = "apartment", rooms: str = "1", lat=43.70, lng=-79.40, poster=()) -> Row:
    return Row(id=i, metro=metro, country="CA", type=type, rooms=rooms, price=price, t=NOW - timedelta(days=days), lat=lat, lng=lng, poster=poster)


def market(n: int = 40, center: float = 2000.0) -> list[Row]:
    # A spread of about ±15% around `center`, every listing a few days apart.
    return [row(i, center * math.exp(0.15 * math.sin(i * 1.7)), days=1 + i * 2) for i in range(1, n + 1)]


class MathTests(SimpleTestCase):
    def test_weighted_quantile_is_the_median_with_equal_weights(self) -> None:
        self.assertAlmostEqual(weighted_quantile([1, 2, 3], [1, 1, 1], 0.5), 2)

    def test_heavier_weight_pulls_the_median(self) -> None:
        self.assertGreater(weighted_quantile([1, 2, 3], [1, 1, 10], 0.5), 2)

    def test_week_becomes_month_and_night_is_not_compared(self) -> None:
        self.assertAlmostEqual(monthly(100, "week"), 433)
        self.assertIsNone(monthly(100, "night"))
        self.assertIsNone(monthly(None, "month"))

    def test_rooms_bucket(self) -> None:
        self.assertEqual([rooms_bucket(None), rooms_bucket(1), rooms_bucket(2.5), rooms_bucket(5)], ["u", "1", "2", "3"])


class VerdictTests(SimpleTestCase):
    def verdict(self, price: float, rows=None, cal=None):
        rows = rows if rows is not None else market()
        target = row(999, price, days=0)
        return evaluate(target, Pools([*rows, target]), cal)

    def test_typical_price_is_fair(self) -> None:
        verdict = self.verdict(2000)
        self.assertEqual(verdict["label"], "fair")
        self.assertLess(verdict["lo"], 2000)
        self.assertGreater(verdict["hi"], 2000)
        self.assertTrue(verdict["min"] < verdict["lo"] < verdict["typical"] < verdict["hi"] < verdict["max"])

    def test_cheaper_and_pricier(self) -> None:
        self.assertEqual(self.verdict(1500)["label"], "low")
        self.assertEqual(self.verdict(2600)["label"], "high")

    def test_far_below_is_a_caution(self) -> None:
        self.assertEqual(self.verdict(1000)["label"], "very_low")

    def test_within_noise_is_never_low_or_high(self) -> None:
        cal = {"groups": {"CA|unit": {"q05": -0.5, "q20": -0.02, "q80": 0.02, "q95": 0.5}}}
        self.assertEqual(self.verdict(1880, cal=cal)["label"], "fair")
        self.assertEqual(self.verdict(2150, cal=cal)["label"], "fair")

    def test_too_few_similar_listings_gives_no_verdict(self) -> None:
        self.assertIsNone(self.verdict(2000, rows=market(5)))

    def test_a_price_far_outside_the_metro_is_not_judged(self) -> None:
        self.assertIsNone(self.verdict(20000))

    def test_the_same_poster_does_not_make_the_market(self) -> None:
        rows = [row(i, 1000, days=i, poster=("a7",)) for i in range(1, 30)] + market(20)
        target = row(999, 2000, days=0, poster=("a7",))
        comps = Pools([*rows, target]).comps(target)
        self.assertTrue(all("a7" not in r.poster for r in comps))

    def test_other_metros_and_types_are_not_compared(self) -> None:
        rows = market() + [row(500 + i, 500, metro=2) for i in range(30)] + [row(600 + i, 500, type="room") for i in range(30)]
        target = row(999, 2000, days=0)
        self.assertTrue(all(r.metro == 1 and r.type == "apartment" for r in Pools([*rows, target]).comps(target)))

    def test_estimate_counts_effective_comparables(self) -> None:
        target = row(999, 2000, days=0)
        est = estimate(target, market())
        self.assertGreater(est.n_eff, pricing.MIN_NEFF)
        self.assertAlmostEqual(math.exp(est.typical), 2000, delta=200)

    def test_calibration_uses_only_older_listings_and_gives_ordered_cuts(self) -> None:
        cal = calibrate(market(120), NOW)
        group = cal["groups"]["CA|unit"]
        self.assertTrue(group["q05"] < group["q20"] < 0 < group["q80"] < group["q95"])
        self.assertGreater(cal["n"], pricing.CALIBRATION_MIN)


class RefreshTests(ApiCase):
    def make(self, number: int, price: int, **data) -> HomeListing:
        listing = self.listing(
            number,
            property_type="apartment",
            rooms=1,
            city="Toronto",
            area="",
            price_amount=price,
            contact_telegram="",
            contact_phone=f"647-555-{number:04d}",
            **data,
        )
        HomePost.objects.filter(pk=listing.post_id).update(author_id=10_000 + number)
        return listing

    def test_active_listings_get_a_verdict_on_their_card(self) -> None:
        for number in range(1, 26):
            self.make(number, 1900 + (number % 5) * 50)
        cheap = self.make(90, 1500)
        unknown = self.make(91, 1950, rental_mode="short_term")
        out = pricing.refresh_price_checks()
        self.assertTrue(out["ok"])
        cheap.refresh_from_db()
        unknown.refresh_from_db()
        self.assertEqual(cheap.price_eval["label"], "low")
        self.assertIsNone(unknown.price_eval)
        self.assertIsNotNone(HomeSettings.load().price_calibration)
        card = public_card(cheap)
        self.assertEqual(card["price_check"]["label"], "low")
        serializer = PublicCardSerializer(data=card)
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_a_listing_that_loses_its_price_loses_its_verdict(self) -> None:
        for number in range(1, 26):
            self.make(number, 2000)
        target = self.make(90, 2000)
        pricing.refresh_price_checks()
        target.refresh_from_db()
        self.assertIsNotNone(target.price_eval)
        HomeListing.objects.filter(pk=target.pk).update(price_amount=None)
        pricing.refresh_price_checks()
        target.refresh_from_db()
        self.assertIsNone(target.price_eval)


class NeighbourhoodTests(SimpleTestCase):
    """Neighbourhood first (1 km kernel, at least MIN_NEFF_NEAR), the metro when too few are near."""

    def test_a_dense_neighbourhood_is_compared_on_its_own(self) -> None:
        target = row(999, 2000, days=0)
        verdict = evaluate(target, Pools([*market(), target]), None)
        self.assertEqual(verdict["scope"], "area")

    def test_too_few_nearby_falls_back_to_the_metro(self) -> None:
        # Every comparable about 6 km away: none inside the neighbourhood kernel.
        rows = [row(i, 2000 * math.exp(0.15 * math.sin(i * 1.7)), days=1 + i * 2, lat=43.755) for i in range(1, 41)]
        target = row(999, 2000, days=0)
        best, scope = pricing.best_estimate(target, Pools([*rows, target]).comps(target))
        self.assertEqual(scope, "metro")
        self.assertIsNotNone(best)

    def test_no_place_means_metro(self) -> None:
        target = row(999, 2000, days=0, lat=None, lng=None)
        _best, scope = pricing.best_estimate(target, market())
        self.assertEqual(scope, "metro")

    def test_the_neighbourhood_price_wins_over_a_pricier_area_nearby(self) -> None:
        # Here 2000, 2.5 km away 3000: the metro kernel mixes them in, the neighbourhood one does not.
        here = [row(i, 2000 * math.exp(0.05 * math.sin(i)), days=1 + i, lat=43.700) for i in range(1, 31)]
        there = [row(100 + i, 3000 * math.exp(0.05 * math.sin(i)), days=1 + i, lat=43.7225) for i in range(1, 31)]
        target = row(999, 2000, days=0)
        comps = Pools([*here, *there, target]).comps(target)
        near, scope = pricing.best_estimate(target, comps)
        metro = estimate(target, comps)
        self.assertEqual(scope, "area")
        self.assertLess(abs(math.exp(near.typical) - 2000), abs(math.exp(metro.typical) - 2000))
        self.assertAlmostEqual(math.exp(near.typical), 2000, delta=120)


class QuoteTests(ApiCase):
    make = RefreshTests.make

    def setUp(self) -> None:
        super().setUp()
        pricing.clear_quote_cache()
        self.addCleanup(pricing.clear_quote_cache)
        for number in range(1, 26):
            self.make(number, 1900 + (number % 5) * 50)

    def get(self, **params):
        query = {"country": "CA", "city": "toronto", "type": "apartment", "rooms": "1", **params}
        return self.client.get("/api/v1/public/price-quote/", query)

    def test_a_typed_price_is_compared_and_nothing_is_stored(self) -> None:
        before = HomeListing.objects.count()
        response = self.get(price="2300")
        self.assertEqual(response.status_code, 200, response.content)
        quote = response.json()["quote"]
        self.assertIn(quote["label"], {"fair", "high"})
        self.assertGreater(quote["diff_pct"], 0)
        self.assertLess(quote["lo"], quote["typical"])
        self.assertEqual(HomeListing.objects.count(), before)
        self.assertIn("max-age=300", response["Cache-Control"])
        cheap = self.get(price="1500").json()["quote"]
        self.assertEqual(cheap["label"], "low")
        self.assertLess(cheap["diff_pct"], 0)

    def test_no_verdict_when_we_cannot_judge(self) -> None:
        self.assertIsNone(self.get(price="90", period="night").json()["quote"])
        self.assertIsNone(self.get(price="2000", type="other").json()["quote"])
        self.assertIsNone(self.get(price="2000", mode="short_term").json()["quote"])

    def test_a_bad_city_or_price_is_a_validation_error(self) -> None:
        self.assertEqual(self.get(price="2000", city="nowhere").status_code, 400)
        self.assertEqual(self.get(price="0").status_code, 400)


class DealFilterTests(ApiCase):
    make = RefreshTests.make

    def test_the_feed_and_the_bot_query_filter_by_label(self) -> None:
        from home.feed import feed_queryset

        for number in range(1, 26):
            self.make(number, 1900 + (number % 5) * 50)
        cheap = self.make(90, 1500)
        pricing.refresh_price_checks()
        response = self.client.get("/api/v1/public/feed/", {"country": "CA", "city": "toronto", "deal": ["low"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([card["id"] for card in response.json()["results"]], [cheap.pk])
        self.assertEqual(self.client.get("/api/v1/public/feed/", {"country": "CA", "city": "toronto", "deal": ["cheap"]}).status_code, 400)
        filters = {"country": "CA", "kind": "offer", "city": "Toronto", "types": [], "min": None, "max": None, "areas": [], "q": "", "term": "", "deal": ["low"]}
        self.assertEqual(list(feed_queryset(filters).values_list("pk", flat=True)), [cheap.pk])
