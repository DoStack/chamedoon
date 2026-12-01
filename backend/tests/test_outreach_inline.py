"""Outreach «glass button» cards: the housing bot's inline mode, for our own outreach accounts only (home/inline_buttons.py)."""

from __future__ import annotations

from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from home import entry, inline_buttons
from home.models import HomeEntry
from outreach.models import (
    InlineCardStatus,
    OutreachAccount,
    OutreachConversation,
    OutreachInlineCard,
    OutreachKind,
    OutreachMessage,
    OutreachSettings,
    OutreachStatus,
    OutreachTurn,
    TurnDirection,
)
from tests.test_outreach_housing import POSTER_ID, HousingOutreachTestCase

SECRET = "inline-test-secret"
NILOOFAR_ID = 7000001
SARA_ID = 7000002
STRANGER_ID = 9999999


@override_settings(OUTREACH_SERVICE_SECRET=SECRET)
class InlineTestCase(HousingOutreachTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.niloofar = OutreachAccount.objects.create(name="niloofar", telegram_user_id=NILOOFAR_ID)
        self.sara = OutreachAccount.objects.create(name="sara", telegram_user_id=SARA_ID)
        self.ad = self.listing()
        self.first = OutreachMessage.objects.create(
            kind=OutreachKind.P1, recipient_username="sara_b", listing=self.ad, country=self.ad.country, city=self.ad.city,
            text="سلام", token="aa11aa11aa11aa11", status=OutreachStatus.SENT, recipient_telegram_id=POSTER_ID, account=self.niloofar,
            sent_at=timezone.now(),
        )
        self.chat = OutreachConversation.objects.create(telegram_user_id=POSTER_ID, username="sara_b", account=self.niloofar, first_message=self.first)
        OutreachTurn.objects.create(conversation=self.chat, direction=TurnDirection.IN, text="سلام، بله")
        self.turn_on(share=100)

    def turn_on(self, *, share: int = 100, on: bool = True) -> None:
        OutreachSettings.objects.update_or_create(pk=1, defaults={"inline_buttons_enabled": on, "inline_buttons_share": share})

    def card(self) -> OutreachInlineCard:
        self.assertTrue(inline_buttons.send_second_message_inline(self.chat))
        return OutreachInlineCard.objects.get(conversation=self.chat)

    def ask(self, from_id: int, query: str) -> dict:
        with mock.patch("home.bot.call") as call:
            inline_buttons.handle_inline_update({"update_id": 1, "inline_query": {"id": "q1", "from": {"id": from_id}, "query": query}})
        [(method, payload)] = [c.args for c in call.call_args_list]
        self.assertEqual(method, "answerInlineQuery")
        self.assertIs(payload["is_personal"], True)
        self.assertEqual(payload["cache_time"], 0)
        return payload


class AllowListTests(InlineTestCase):
    def test_the_card_account_gets_one_result_with_both_buttons(self) -> None:
        card = self.card()
        payload = self.ask(NILOOFAR_ID, inline_buttons.query_for(card))
        [result] = payload["results"]
        self.assertEqual(result["id"], f"ib{card.pk}")
        rows = result["reply_markup"]["inline_keyboard"]
        self.assertEqual([row[0]["text"] for row in rows], [inline_buttons.OPEN_POSTER, inline_buttons.NOTIFY])
        self.assertIn(f"startapp=", rows[0][0]["url"])
        self.assertIn(f"src-ib-{card.token}", rows[0][0]["url"])
        self.assertIn(f"start=ib{card.token}", rows[1][0]["url"])

    def test_a_stranger_gets_nothing_even_with_a_valid_query(self) -> None:
        card = self.card()
        with self.assertLogs("home", "INFO") as logs:
            payload = self.ask(STRANGER_ID, inline_buttons.query_for(card))
        self.assertEqual(payload["results"], [])
        self.assertIn("inline_refused reason=not_allowed", logs.output[0])
        self.assertNotIn(str(STRANGER_ID), "".join(logs.output))

    def test_a_disabled_account_gets_nothing(self) -> None:
        card = self.card()
        OutreachAccount.objects.filter(pk=self.niloofar.pk).update(enabled=False)
        self.assertEqual(self.ask(NILOOFAR_ID, inline_buttons.query_for(card))["results"], [])

    def test_a_stranger_typing_anything_gets_nothing(self) -> None:
        self.assertEqual(self.ask(STRANGER_ID, "")["results"], [])
        self.assertEqual(self.ask(STRANGER_ID, "toronto room")["results"], [])

    def test_another_of_our_accounts_cannot_render_this_card(self) -> None:
        card = self.card()
        self.assertEqual(self.ask(SARA_ID, inline_buttons.query_for(card))["results"], [])

    def test_bad_signature_is_rejected(self) -> None:
        card = self.card()
        good = inline_buttons.query_for(card)
        bad = good[:-1] + ("A" if good[-1] != "A" else "B")
        self.assertEqual(self.ask(NILOOFAR_ID, bad)["results"], [])
        self.assertEqual(inline_buttons.verified_card(NILOOFAR_ID, bad), (None, "bad_signature"))
        # Another card's id with this card's signature.
        self.assertEqual(inline_buttons.verified_card(NILOOFAR_ID, f"c{card.pk + 1}.{good.split('.')[1]}")[1], "bad_signature")

    def test_no_secret_no_card(self) -> None:
        card = self.card()
        query = inline_buttons.query_for(card)
        with self.settings(OUTREACH_SERVICE_SECRET=""):
            self.assertEqual(inline_buttons.query_for(card), "")
            self.assertEqual(self.ask(NILOOFAR_ID, query)["results"], [])

    def test_a_sent_or_old_card_is_never_rendered_again(self) -> None:
        card = self.card()
        query = inline_buttons.query_for(card)
        OutreachInlineCard.objects.filter(pk=card.pk).update(status=InlineCardStatus.SENT)
        self.assertEqual(self.ask(NILOOFAR_ID, query)["results"], [])
        OutreachInlineCard.objects.filter(pk=card.pk).update(status=InlineCardStatus.QUEUED, created_at=timezone.now() - timedelta(hours=7))
        self.assertEqual(self.ask(NILOOFAR_ID, query)["results"], [])

    def test_photo_result_when_the_ad_has_a_photo(self) -> None:
        card = self.card()
        photos = [{"full": "https://cdn.example/full.jpg", "thumb": "https://cdn.example/thumb.jpg"}]
        with mock.patch("home.feed.photos_for", return_value=photos):
            [result] = self.ask(NILOOFAR_ID, inline_buttons.query_for(card))["results"]
        self.assertEqual((result["type"], result["photo_url"], result["parse_mode"]), ("photo", photos[0]["full"], "HTML"))
        self.assertIn("چمدون", result["caption"])

    def test_chosen_result_feedback_is_counted_for_our_account_only(self) -> None:
        card = self.card()
        self.assertFalse(inline_buttons.handle_chosen({"result_id": f"ib{card.pk}", "from": {"id": STRANGER_ID}}))
        self.assertTrue(inline_buttons.handle_chosen({"result_id": f"ib{card.pk}", "from": {"id": NILOOFAR_ID}}))
        card.refresh_from_db()
        self.assertIsNotNone(card.chosen_at)

    def test_the_bot_routes_inline_updates_before_anything_else(self) -> None:
        from home import botchat

        with mock.patch("home.inline_buttons.handle_inline_update") as handled:
            botchat.handle_update({"update_id": 2, "inline_query": {"id": "q", "from": {"id": STRANGER_ID}, "query": ""}})
        handled.assert_called_once()


class VariantTests(InlineTestCase):
    def test_assignment_is_stable(self) -> None:
        self.turn_on(share=50)
        self.assertEqual(inline_buttons.assign_variant(self.chat, roll=lambda: 0.1), "inline")
        self.assertEqual(inline_buttons.assign_variant(self.chat, roll=lambda: 0.9), "inline")
        self.chat.refresh_from_db()
        self.assertEqual(self.chat.inline_variant, "inline")
        self.assertIsNotNone(self.chat.inline_variant_at)
        fresh = OutreachConversation.objects.get(pk=self.chat.pk)
        self.assertEqual(inline_buttons.assign_variant(fresh, roll=lambda: 0.99), "inline")

    def test_share_splits_and_plain_sends_no_card(self) -> None:
        self.turn_on(share=50)
        self.assertFalse(inline_buttons.send_second_message_inline(self.chat, roll=lambda: 0.7))
        self.chat.refresh_from_db()
        self.assertEqual(self.chat.inline_variant, "plain")
        self.assertFalse(OutreachInlineCard.objects.exists())
        self.assertFalse(inline_buttons.send_second_message_inline(self.chat, roll=lambda: 0.0))

    def test_switched_off_draws_nothing(self) -> None:
        self.turn_on(on=False)
        self.assertFalse(inline_buttons.send_second_message_inline(self.chat))
        self.chat.refresh_from_db()
        self.assertEqual(self.chat.inline_variant, "")

    def test_never_before_a_reply_and_never_twice(self) -> None:
        self.chat.turns.all().delete()
        self.assertFalse(inline_buttons.send_second_message_inline(self.chat))
        OutreachTurn.objects.create(conversation=self.chat, direction=TurnDirection.IN, text="بله")
        self.assertTrue(inline_buttons.send_second_message_inline(self.chat))
        self.assertTrue(inline_buttons.send_second_message_inline(self.chat))
        self.assertEqual(OutreachInlineCard.objects.count(), 1)

    def test_unknown_account_id_draws_nothing(self) -> None:
        OutreachAccount.objects.filter(pk=self.niloofar.pk).update(telegram_user_id=None)
        self.chat.refresh_from_db()
        self.assertFalse(inline_buttons.send_second_message_inline(self.chat))
        self.assertEqual(OutreachConversation.objects.get(pk=self.chat.pk).inline_variant, "")


class WorkerTests(InlineTestCase):
    def headers(self) -> dict:
        return {"HTTP_X_OUTREACH_SECRET": SECRET}

    def test_claim_send_and_report(self) -> None:
        card = self.card()
        self.assertEqual(self.client.post("/api/outreach/inline/next/", {"account": "sara"}, content_type="application/json", **self.headers()).json(), {"card": None})
        got = self.client.post("/api/outreach/inline/next/", {"account": "niloofar"}, content_type="application/json", **self.headers()).json()["card"]
        self.assertEqual(got["card_id"], card.pk)
        self.assertEqual(got["telegram_user_id"], POSTER_ID)
        self.assertEqual(got["query"], inline_buttons.query_for(card))
        self.assertIsNone(self.client.post("/api/outreach/inline/next/", {"account": "niloofar"}, content_type="application/json", **self.headers()).json()["card"])
        with mock.patch("telemetry.capture") as capture:
            done = self.client.post(f"/api/outreach/inline/{card.pk}/result/", {"ok": True, "telegram_message_id": 55}, content_type="application/json", **self.headers())
        self.assertEqual(done.json()["status"], "sent")
        self.assertEqual(capture.call_args.args[0], "outreach_inline_sent")

    def test_endpoints_need_the_service_secret(self) -> None:
        self.card()
        response = self.client.post("/api/outreach/inline/next/", {"account": "niloofar"}, content_type="application/json", HTTP_X_OUTREACH_SECRET="nope")
        self.assertIn(response.status_code, {401, 403})

    def test_switch_off_after_queueing_stops_the_card(self) -> None:
        card = self.card()
        self.turn_on(on=False)
        self.assertIsNone(inline_buttons.next_card("niloofar"))
        card.refresh_from_db()
        self.assertEqual((card.status, card.error), (InlineCardStatus.FAILED, "disabled"))

    def test_failure_tells_mohammad(self) -> None:
        card = self.card()
        inline_buttons.next_card("niloofar")
        with mock.patch("outreach.notify.tell_mohammad") as told:
            inline_buttons.card_result(card.pk, ok=False, error="PEER_UNKNOWN")
        card.refresh_from_db()
        self.assertEqual(card.status, InlineCardStatus.FAILED)
        told.assert_called_once()

    def test_heartbeat_records_the_account_id_once(self) -> None:
        OutreachAccount.objects.create(name="monis")
        self.client.post("/api/outreach/heartbeat/", {"account": "monis", "telegram_user_id": 7000003}, content_type="application/json", **self.headers())
        self.assertEqual(OutreachAccount.objects.get(name="monis").telegram_user_id, 7000003)
        # Someone else's id never moves to another account.
        self.assertFalse(inline_buttons.record_account_identity("monis", NILOOFAR_ID))
        self.assertEqual(OutreachAccount.objects.get(name="monis").telegram_user_id, 7000003)


class TapAndReportTests(InlineTestCase):
    def test_entry_reads_ib_sources(self) -> None:
        self.assertEqual(entry.source_of("ibabcde12345")[0], "ib")
        self.assertEqual(entry.source_of("home_de_berlin_l5_src-ib-abcde12345")[0], "ib")
        self.assertEqual(entry.source_of("alert_home_de_berlin_m600_src-ib-abcde12345")[0], "ib")
        self.assertEqual(inline_buttons.token_in("alert_home_de_berlin_m600_src-ib-abcde12345"), "abcde12345")
        self.assertEqual(inline_buttons.token_in("ibabcde12345"), "abcde12345")

    def test_only_the_recipient_tap_counts(self) -> None:
        card = self.card()
        entry.record_open(STRANGER_ID, f"home_de_berlin_l{self.ad.pk}_src-ib-{card.token}")
        card.refresh_from_db()
        self.assertIsNone(card.tapped_at)
        with mock.patch("telemetry.capture") as capture:
            entry.record_open(POSTER_ID, f"home_de_berlin_l{self.ad.pk}_src-ib-{card.token}")
        card.refresh_from_db()
        self.assertIsNotNone(card.tapped_at)
        self.assertIn("outreach_inline_tap", [c.args[0] for c in capture.call_args_list])

    def test_bot_start_tap(self) -> None:
        card = self.card()
        entry.record_bot_start({"id": POSTER_ID, "first_name": "سارا", "username": "sara_b"}, f"/start ib{card.token}")
        card.refresh_from_db()
        self.assertIsNotNone(card.tapped_at)

    def test_report_numbers_by_variant(self) -> None:
        card = self.card()
        inline_buttons.next_card("niloofar")
        inline_buttons.card_result(card.pk, ok=True, telegram_message_id=9)
        entry.record_open(POSTER_ID, f"home_de_berlin_l{self.ad.pk}_src-ib-{card.token}")
        OutreachMessage.objects.filter(pk=self.first.pk).update(active_at=timezone.now())
        # A plain conversation: assigned, opened nothing.
        other = OutreachConversation.objects.create(telegram_user_id=5551002, username="ali", account=self.sara)
        OutreachConversation.objects.filter(pk=other.pk).update(inline_variant="plain", inline_variant_at=timezone.now())
        rows = inline_buttons.inline_report(7)
        self.assertEqual(rows["inline"], {"conversations": 1, "sent": 1, "tapped": 1, "opened": 1, "bot_start": 0, "active": 1})
        self.assertEqual(rows["plain"], {"conversations": 1, "sent": 1, "tapped": 0, "opened": 0, "bot_start": 0, "active": 0})
        self.assertEqual(HomeEntry.objects.filter(source="ib").count(), 1)
        out = StringIO()
        call_command("outreach_inline_report", "--days", "7", stdout=out)
        self.assertIn("inline", out.getvalue())
        self.assertIn("100%", out.getvalue())
