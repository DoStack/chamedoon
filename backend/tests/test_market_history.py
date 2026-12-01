from __future__ import annotations

import importlib
from datetime import datetime, timezone as dt_timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from market.ingest import ingest_all_market_channels, ingest_market_channel, market_ingest_usernames
from market.models import MarketIngestState, MarketPost, MarketRole
from market.parse import preview_is_members_only
from market.telegram_history import (
    HistoryReader,
    history_credentials,
    market_invite_sources,
    message_to_raw,
    reader_credentials,
    source_readers,
)


class MigrationHistoryTests(TestCase):
    def test_applied_market_migrations_keep_the_original_user_dependency(self) -> None:
        older = importlib.import_module("market.migrations.0007_reassign_imported_owners")
        newer = importlib.import_module("market.migrations.0008_normalize_user_first_names")
        self.assertIn(("users", "0001_initial"), older.Migration.dependencies)
        self.assertNotIn(("users", "0002_user_origin_and_botstart"), older.Migration.dependencies)
        self.assertIn(("users", "0001_initial"), newer.Migration.dependencies)
        self.assertNotIn(("users", "0002_user_origin_and_botstart"), newer.Migration.dependencies)


class TelegramHistoryTests(TestCase):
    def test_message_to_raw_keeps_the_sender_and_private_link(self) -> None:
        message = SimpleNamespace(
            id=42,
            date=datetime(2026, 10, 10, 8, 0, tzinfo=dt_timezone.utc),
            message="#مسافر تهران به تورنتو",
            action=None,
            views=4,
            photo=None,
            post_author="",
            sender=SimpleNamespace(username="traveler", first_name="Ali", last_name=""),
        )
        raw = message_to_raw("koolbarcanada-group", message, public_username="", chat_id=99)
        self.assertIsNotNone(raw)
        assert raw is not None
        self.assertEqual(raw["author_username"], "traveler")
        self.assertEqual(raw["author_name"], "Ali")
        self.assertEqual(raw["source_url"], "https://t.me/c/99/42")
        self.assertEqual(raw["telegram_message_id"], 42)

    def test_message_to_raw_skips_service_messages_and_the_group_itself(self) -> None:
        service = SimpleNamespace(id=1, date=timezone.now(), message="joined", action=object(), sender=None)
        self.assertIsNone(message_to_raw("group", service))
        own = SimpleNamespace(
            id=2,
            date=timezone.now(),
            message="hello",
            action=None,
            views=None,
            photo=None,
            post_author="",
            sender=SimpleNamespace(username="koolbarcanada-group", first_name="", last_name=""),
        )
        raw = message_to_raw("koolbarcanada-group", own, chat_id=5)
        assert raw is not None
        self.assertEqual(raw["author_username"], "")

    def test_members_only_page_is_not_an_empty_channel(self) -> None:
        html = '<div class="tgme_page_wrap"><a class="tgme_page_action">View in Telegram</a></div>'
        self.assertTrue(preview_is_members_only(html))
        self.assertFalse(preview_is_members_only('<div class="tgme_widget_message_wrap"></div>'))

    @override_settings(
        MARKET_TG_API_ID=9,
        MARKET_TG_API_HASH="market-hash",
        MARKET_TG_SESSION="market-session",
        OUTREACH_TG_API_ID=1,
        OUTREACH_TG_API_HASH="outreach-hash",
        OUTREACH_TG_SESSION="outreach-session",
    )
    def test_member_session_is_preferred_for_group_reads(self) -> None:
        self.assertEqual(history_credentials()[:3], (9, "market-hash", "market-session"))

    @override_settings(
        MARKET_TG_API_ID=0,
        MARKET_TG_API_HASH="",
        MARKET_TG_SESSION="",
        OUTREACH_TG_API_ID=1,
        OUTREACH_TG_API_HASH="outreach-hash",
        OUTREACH_TG_SESSION="outreach-session",
    )
    def test_group_reads_fall_back_to_the_outreach_session(self) -> None:
        self.assertEqual(history_credentials()[:3], (1, "outreach-hash", "outreach-session"))

    @override_settings(MARKET_SOURCE_INVITES="koolbarcanada-group:mRng6VpbVNwzMDNh", MARKET_CHANNEL_USERNAMES="koolbarcanada")
    def test_groups_are_ingest_sources_and_get_a_state_row(self) -> None:
        self.assertEqual(market_ingest_usernames(), ["koolbarcanada", "koolbarcanada-group"])
        result = ingest_market_channel(username="koolbarcanada-group", head_pages=1, backfill_pages=0, days=1)
        self.assertTrue(result.get("skipped"))
        state = MarketIngestState.objects.get(channel_username="koolbarcanada-group")
        self.assertIn("member", state.last_error)
        self.assertEqual(MarketPost.objects.count(), 0)

    @override_settings(MARKET_SOURCE_INVITES=" canada : mRng6VpbVNwzMDNh , barehash ")
    def test_invite_sources_parse_keys_and_hashes(self) -> None:
        sources = market_invite_sources()
        self.assertEqual(sources["canada"], "mRng6VpbVNwzMDNh")
        self.assertEqual(sources["invite-barehash"], "barehash")

    def test_ingest_accepts_posts_without_preview_html(self) -> None:
        posted_at = timezone.now()

        def fetch(_username: str, _before: int | None):
            return [
                {
                    "channel_username": "koolbarcanada-group",
                    "telegram_message_id": 7,
                    "posted_at": posted_at,
                    "text": "#مسافر\nمبدا : تهران\nمقصد : تورنتو\nقبول بار تا 10 کیلو",
                    "views": 3,
                    "has_photo": False,
                    "author_username": "traveler",
                    "author_name": "Ali",
                    "source_url": "https://t.me/c/99/7",
                }
            ]

        result = ingest_market_channel(
            username="koolbarcanada-group",
            fetch_page=fetch,
            head_pages=1,
            backfill_pages=0,
            days=1,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["created"], 1)
        post = MarketPost.objects.get()
        self.assertEqual(post.role, MarketRole.SUPPLY)
        self.assertEqual(post.author_username, "traveler")
        self.assertEqual(post.source_url, "https://t.me/c/99/7")

    @override_settings(
        OUTREACH_TG_API_ID=1,
        OUTREACH_TG_API_HASH="hash",
        OUTREACH_TG_SESSION="session",
        MARKET_CHANNEL_USERNAMES="koolbarcanada",
        MARKET_SOURCE_INVITES="koolbarcanada-group:mRng6VpbVNwzMDNh",
    )
    @patch("market.ingest.fetch_preview_page")
    @patch("market.ingest.HistoryReader")
    def test_daily_ingest_reads_private_groups_with_the_telegram_account(self, reader_cls, preview) -> None:
        reader = reader_cls.return_value
        posted_at = timezone.now()

        def page(username: str, _before: int | None):
            if username != "koolbarcanada-group":
                return []
            return [
                {
                    "channel_username": username,
                    "telegram_message_id": 42,
                    "posted_at": posted_at,
                    "text": "#مسافر\nمبدا : تهران\nمقصد : تورنتو",
                    "views": 1,
                    "has_photo": False,
                    "author_username": "traveler",
                    "author_name": "Ali",
                    "source_url": "https://t.me/c/1/42",
                }
            ]

        reader.page.side_effect = page
        result = ingest_all_market_channels(days=1)
        preview.assert_not_called()
        reader.open.assert_called_once()
        reader.close.assert_called_once()
        self.assertEqual(result["created"], 1)
        self.assertTrue(MarketPost.objects.filter(channel_username="koolbarcanada-group", telegram_message_id=42).exists())


class HeadScanTests(TestCase):
    def test_head_scan_reads_every_new_page_until_it_meets_stored_posts(self) -> None:
        """A busy group posts more than one page between runs; the gap must not be skipped."""
        now = timezone.now()

        def raw(message_id: int) -> dict:
            return {
                "channel_username": "koolbarcanada-group",
                "telegram_message_id": message_id,
                "posted_at": now,
                "text": f"#مسافر مبدا تهران مقصد تورنتو {message_id}",
                "source_url": f"https://t.me/c/99/{message_id}",
            }

        for message_id in range(1, 31):
            MarketPost.objects.create(
                channel_username="koolbarcanada-group",
                telegram_message_id=message_id,
                posted_at=now,
                text="old",
            )
        newest = 120
        calls = []

        def fetch(_username: str, before: int | None):
            calls.append(before)
            top = (before or newest + 1) - 1
            return [raw(message_id) for message_id in range(top, max(top - 30, 0), -1)]

        result = ingest_market_channel(username="koolbarcanada-group", fetch_page=fetch, days=1)

        self.assertTrue(result["ok"])
        self.assertEqual(result["created"], 90)
        self.assertEqual(MarketPost.objects.filter(channel_username="koolbarcanada-group").count(), 120)
        self.assertEqual(len(calls), 4)


class SourceReaderTests(SimpleTestCase):
    @override_settings(MARKET_SOURCE_READERS=" koolbarcanada-group : Sara , bad, :x ")
    def test_source_readers_parse(self) -> None:
        self.assertEqual(source_readers(), {"koolbarcanada-group": "sara"})

    @override_settings(MARKET_TG_API_ID=9, MARKET_TG_API_HASH="market-hash", MARKET_TG_SESSION_SARA="sara-session")
    def test_reader_uses_the_market_app_keys_by_default(self) -> None:
        self.assertEqual(reader_credentials("sara"), (9, "market-hash", "sara-session"))

    @override_settings(MARKET_TG_API_ID=9, MARKET_TG_API_HASH="market-hash")
    def test_reader_without_session_is_not_configured(self) -> None:
        with patch.dict("os.environ", {}, clear=False):
            self.assertIsNone(reader_credentials("nobody"))

    @override_settings(MARKET_SOURCE_READERS="koolbarcanada-group:sara")
    def test_mapped_source_uses_its_reader_and_others_the_main_one(self) -> None:
        reader = HistoryReader()
        main, sara = object(), object()
        reader._client = main
        reader._readers = {"sara": sara}
        self.assertIs(reader._client_for("koolbarcanada-group"), sara)
        self.assertIs(reader._client_for("koolbarcanada"), main)
        self.assertEqual(reader.clients(), [main, sara])
        reader._loop.close()

    @override_settings(MARKET_SOURCE_READERS="koolbarcanada-group:sara")
    def test_mapped_source_falls_back_when_its_reader_is_not_open(self) -> None:
        reader = HistoryReader()
        main = object()
        reader._client = main
        self.assertIs(reader._client_for("koolbarcanada-group"), main)
        reader._loop.close()

    def test_invites_are_read_before_the_event_loop(self) -> None:
        """Async code must not query the database (SynchronousOnlyOperation broke every group read)."""
        reader = HistoryReader()

        async def fake_open() -> None:
            return None

        with patch("market.telegram_history.market_invite_sources", return_value={"koolbarcanada-group": "hash"}):
            with patch.object(reader, "_open", fake_open):
                reader.open()
        with patch("market.telegram_history.market_invite_sources", side_effect=AssertionError("database read in async")):
            self.assertEqual(reader._known_invites(), {"koolbarcanada-group": "hash"})
        reader._loop.close()
