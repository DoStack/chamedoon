from decimal import Decimal

from django.test import SimpleTestCase

from home.review import quebec_rooms, quebec_size

# Post 113722 (listing 7234, #355): a Montreal lease transfer, stored as rooms 2 and «آپارتمان 2.5 خوابه».
P113722 = (
    "#انتقال_اجاره #LeaseTransfer #Montreal\n\n🏠 انتقال اجاره آپارتمان ۲½ روشن و تمیز در مرکز مونترال\n\n"
    "📍 آدرس: 1950 Avenue Lincoln – Château Lincoln\n\nیک واحد ۲½ روشن، تمیز و خوش‌نقشه در موقعیت بسیار خوب، مناسب برای یک نفر یا زوج.\n"
    "💰 اجاره ماهانه: ۱٬۳۴۵ دلار"
)


class QuebecRoomsTests(SimpleTestCase):
    """Audit 2026-11-11 13:17, rule 67: a Quebec «N½» is N - 2 bedrooms, never N."""

    def fields(self, rooms, summary="", country="CA"):
        return {"country": country, "rooms": rooms, "summary_fa": summary}

    def test_post_113722_has_no_bedroom_count(self) -> None:
        fields = self.fields(Decimal("2"), "آپارتمان 2.5 خوابه در مرکز مونترال با اجاره 1,345 دلار.")
        quebec_rooms(fields, P113722)
        self.assertIsNone(fields["rooms"])
        self.assertEqual(fields["summary_fa"], "استودیو 2½ در مرکز مونترال با اجاره 1,345 دلار.")
        self.assertNotIn("خوابه", fields["summary_fa"])

    def test_sizes_map_to_bedrooms(self) -> None:
        for text, beds in (("4½ à louer", Decimal("2")), ("آپارتمان ۳ و نیم", Decimal("1")), ("5 1/2 Rosemont", Decimal("3")), ("1½ studio", None)):
            fields = self.fields(Decimal("9"))
            quebec_rooms(fields, text)
            self.assertEqual(fields["rooms"], beds, text)

    def test_a_written_bedroom_count_or_another_country_stands(self) -> None:
        fields = self.fields(Decimal("2"))
        quebec_rooms(fields, "4½ with 2 bedrooms")
        self.assertEqual(fields["rooms"], Decimal("2"))
        fields = self.fields(Decimal("2"), country="DE")
        quebec_rooms(fields, "2½ Zimmer")
        self.assertEqual(fields["rooms"], Decimal("2"))

    def test_other_halves_are_not_sizes(self) -> None:
        self.assertIsNone(quebec_size("۲ و نیم ماه اجاره"))
        self.assertIsNone(quebec_size("فقط ۳ و نیم دقیقه تا مترو"))
        self.assertIsNone(quebec_size("1,345 دلار"))


from home.review import unwritten_bedrooms  # noqa: E402

# Listing 12273 (audit 2026-12-18): the post names no bedroom count and no size, the model invented rooms 2.
P12273 = (
    "#انتقال_لیز #Montreal\n\nانتقال لیز آپارتمان تقاطع cote-des-neiges و cote-sainte-catherine\n"
    "اجاره ۱۰۲۰ دلار با همه قبوض، از اول ژانویه تا پایان اوت."
)


class StudioRuleTests(SimpleTestCase):
    def fields(self, rooms, fa="", en="", ptype="apartment", country="CA"):
        return {"country": country, "rooms": rooms, "property_type": ptype, "summary_fa": fa, "summary_en": en}

    def run_rules(self, fields, text):
        quebec_rooms(fields, text)
        unwritten_bedrooms(fields, text)
        return fields

    def test_12273_no_count_means_no_rooms(self) -> None:
        f = self.run_rules(self.fields(Decimal("2"), "انتقال لیز آپارتمان دو خوابه در مونترال.", "2-bedroom apartment lease transfer in Montreal."), P12273)
        self.assertIsNone(f["rooms"])
        self.assertNotIn("خوابه", f["summary_fa"])
        self.assertNotIn("bedroom", f["summary_en"])

    def test_digit_bedroom_phrases_are_removed(self) -> None:
        f = self.run_rules(self.fields(Decimal("2"), "آپارتمان ۲ خوابه در مونترال", "A 2 bedroom flat"), "اجاره در مونترال ۹۰۰ دلار")
        self.assertIsNone(f["rooms"])
        self.assertNotIn("خوابه", f["summary_fa"])

    def test_studio_sizes_are_studios(self) -> None:
        for text in ("واحد استودیو ۲½ در مونترال", "آپارتمان ۲ ۱/۲ مونترال", "2.5 apartment Montreal", "آپارتمان ۱ و نیم"):
            f = self.run_rules(self.fields(Decimal("2"), "آپارتمان ۲ خوابه", "2-bedroom apartment"), text)
            self.assertEqual(f["property_type"], "studio", text)
            self.assertIsNone(f["rooms"], text)
            self.assertNotIn("خوابه", f["summary_fa"], text)
            self.assertNotIn("bedroom", f["summary_en"], text)
            self.assertIn("½", f["summary_fa"], text)
            self.assertIn("½ studio", f["summary_en"], text)

    def test_four_and_a_half_is_two_bedroom_apartment(self) -> None:
        f = self.run_rules(self.fields(Decimal("4")), "آپارتمان ۴½ مونترال")
        self.assertEqual((f["rooms"], f["property_type"]), (Decimal("2"), "apartment"))

    def test_written_bedrooms_stand(self) -> None:
        f = self.run_rules(self.fields(Decimal("2"), "آپارتمان ۲ خوابه"), "۴½، ۲ خوابه مونترال")
        self.assertEqual((f["rooms"], f["property_type"]), (Decimal("2"), "apartment"))
        self.assertEqual(f["summary_fa"], "آپارتمان ۲ خوابه")
        for text in ("2BR in Toronto", "two bedrooms near metro", "دوخوابه نزدیک مترو", "1 Bedroom plus Den", "bedrooms: 2"):
            f = self.run_rules(self.fields(Decimal("2"), "x ۲ خوابه"), text)
            self.assertEqual(f["rooms"], Decimal("2"), text)

    def test_german_zimmer_unchanged(self) -> None:
        f = self.run_rules(self.fields(Decimal("2"), country="DE"), "2-Zimmer Wohnung in Berlin")
        self.assertEqual(f["rooms"], Decimal("2"))
        f = self.run_rules(self.fields(Decimal("2"), country="DE"), "2½ Zimmer Wohnung")
        self.assertEqual(f["rooms"], Decimal("2"))


class StudioMigrationTests(SimpleTestCase):
    def test_fixes_fit_the_columns_and_follow_the_rule(self) -> None:
        import importlib

        fixes = importlib.import_module("home.migrations.0056_studio_rule_data_fix").FIXES
        self.assertIn(12273, fixes)
        for property_type, rooms, fa, en in fixes.values():
            self.assertEqual(property_type, "studio") if "استودیو" in fa and rooms is None else None
            self.assertLessEqual(len(fa), 500)
            self.assertLessEqual(len(en), 500)
        self.assertEqual(fixes[12273][:2], ("studio", None))
        self.assertNotIn("خواب", fixes[12273][2])
        self.assertNotIn("bedroom", fixes[12273][3])
