"""Home post rules: the six ads the proposal found misleading must be rejected, a clean ad must pass, reposts are one home."""

from __future__ import annotations

from tests.test_content import Base, listing

from home.feedposts import rules

CLEAN = "Bright one bedroom apartment in North York near Finch station, $1,750 per month, bills extra, lease 12 months, no pets. Contact @owner1"


class BadAds(Base):
    def make(self, text, **extra):
        extra.setdefault("type", "apartment")
        extra.setdefault("price", 1750)
        extra.setdefault("city", "Toronto")
        extra.setdefault("area", "North York")
        return listing(self.source, text, **extra)

    def test_clean_ad_passes(self) -> None:
        self.assertEqual(rules.reasons(self.make(CLEAN)), [])

    def test_10976_dining_room_priced_like_a_one_bedroom(self) -> None:
        ad = "Dining room for rent in a 2 bedroom apartment in North York, $1,750 per month, near Finch station. Contact @a10976"
        self.assertIn(rules.ROOM_OF_HOME, rules.reasons(self.make(ad)))

    def test_10795_takeover_fee(self) -> None:
        ad = "Wohnung in Berlin Mitte 1.200 EUR warm, Übernahme der Möbel 8.000 EUR, ab sofort. Contact @a10795"
        item = listing(self.source, ad, type="apartment", price=1200, city="Berlin", area="Mitte")
        item.country = "DE"
        self.assertIn(rules.FEE, rules.reasons(item))

    def test_10795_abloese_word_alone(self) -> None:
        ad = "Schöne 2 Zimmer Wohnung, 1200 EUR warm, Ablöse nach Absprache, ab Januar frei"
        item = listing(self.source, ad, type="apartment", price=1200, city="Berlin", area="Mitte")
        item.country = "DE"
        self.assertIn(rules.FEE, rules.reasons(item))

    def test_10976_real_persian_ad_only_the_dining_room_is_rented(self) -> None:
        ad = ("سابلیت یک خونه یک خوابه کامل. روبه‌روی کوندیشن مال و کتابخانه. فقط داینینگ روم اجاره داده می‌شود (در عکس‌ها مشخص است). "
              "اتاق خواب اجاره داده نمی‌شود. اجاره: ۶۵۰ دلار (همه‌چیز اینکلود)")
        item = listing(self.source, ad, type="apartment", price=650, city="Montreal", area="Conditon Mall and Library")
        self.assertIn(rules.ROOM_OF_HOME, rules.reasons(item))

    def test_10795_real_persian_ad_renovation_amount_asked(self) -> None:
        ad = ("منطقه Süderstr، ۵۵ متر. اجاره فعلی: ماهی ۷۵۰ یورو؛ ممکن است صاحبخانه برای قرارداد جدید کمی افزایش دهد. "
              "مبلغ درخواستی بابت بازسازی و کارهای انجام‌شده: ۸٬۰۰۰ یورو. امکان تحویل با تمام یا بخشی از وسایل وجود دارد.")
        item = listing(self.source, ad, type="apartment", price=750, city="Hamburg", area="Süderstr")
        item.country = "DE"
        self.assertIn(rules.FEE, rules.reasons(item))

    def test_10390_newmarket_stored_as_north_york(self) -> None:
        ad = "One bedroom basement apartment in Newmarket, $1,100 a month, parking included, utilities extra, available now"
        self.assertIn(rules.PLACE_MISMATCH, rules.reasons(self.make(ad, type="basement", price=1100)))

    def test_10083_basement_stored_as_house(self) -> None:
        ad = "Renovated basement unit with separate entrance in North York, $1,300 per month, 1/3 of utilities. Contact @a10083"
        self.assertIn(rules.WRONG_TYPE, rules.reasons(self.make(ad, type="house", price=1300)))

    def test_10359_basement_stored_as_apartment(self) -> None:
        ad = "بیسمنت دو خوابه در نورث یورک، ماهی ۱۴۰۰ دلار، پارکینگ دارد، قبض‌ها جدا. @a10359"
        self.assertIn(rules.WRONG_TYPE, rules.reasons(self.make(ad, type="apartment", price=1400)))

    def test_10867_stored_price_differs_from_ad(self) -> None:
        ad = "Spacious 2 bedroom apartment in North York, $2,000 per month, available Jan 1, lease 12 months. Contact @a10867"
        self.assertIn(rules.PRICE_NOT_IN_AD, rules.reasons(self.make(ad, price=1900)))

    def test_price_for_one_person(self) -> None:
        ad = "Two bedroom apartment in North York near Finch, $900 per person, bills extra, available Jan 1. Contact @x"
        self.assertIn(rules.PART_PRICE, rules.reasons(self.make(ad, price=900)))

    def test_prices_read_in_other_writings(self) -> None:
        self.assertEqual(rules.numbers_in("1,900 or 1.9k or ۱۹۰۰ or 1 900"), {1900, 1, 9, 900})
        self.assertIn(1750, rules.numbers_in("$1750/mo"))

    def test_no_text_is_rejected(self) -> None:
        self.assertEqual(rules.reasons(self.make("short")), [rules.NO_TEXT])


class Reposts(Base):
    def test_11879_and_9964_are_one_home(self) -> None:
        ad = "Bright one bedroom apartment in North York near Finch station, $1,750 per month, bills extra, lease 12 months. Contact @same"
        a = listing(self.source, ad, type="apartment", price=1750, area="North York", contact_telegram="same")
        b = listing(self.source, ad + " (posted again)", type="apartment", price=1750, area="North York", contact_telegram="same")
        self.assertTrue(rules.same_home(a, b))

    def test_11879_9964_same_ad_in_persian_and_english_without_contact(self) -> None:
        fa = "در نورث ونکور سوییت یک خوابه تازه تعمیر کفپوش سنگ لاندری کامل یک دقیقه تا ایستگاه اتوبوس مبله اینکلود اینترنت و آب مصرفی No pets $1850"
        en = "North Vancouver One bedroom furnish includes wifi and water Full repairs have just been completed One minute to the bus stop No pets $1850"
        a = listing(self.source, fa, type="apartment", price=1850, city="North Vancouver")
        b = listing(self.source, en, type="apartment", price=1850, city="Vancouver", area="North Vancouver")
        self.assertTrue(rules.same_home(a, b))

    def test_same_price_other_place_is_not_a_repost(self) -> None:
        a = listing(self.source, "One bedroom furnished in North Vancouver, $1850 no pets", type="apartment", price=1850, city="Vancouver", area="North Vancouver")
        b = listing(self.source, "One bedroom furnished in Burnaby near the station, $1850 no pets", type="apartment", price=1850, city="Vancouver", area="Burnaby")
        self.assertFalse(rules.same_home(a, b))

    def test_other_home_is_not(self) -> None:
        a = listing(self.source, "Bright one bedroom apartment in North York, $1,750 per month, contact @one", type="apartment", price=1750, area="North York", contact_telegram="one")
        b = listing(self.source, "Cozy basement near Scarborough town centre, $1,100 per month, contact @two", type="basement", price=1100, area="Scarborough", contact_telegram="two")
        self.assertFalse(rules.same_home(a, b))
