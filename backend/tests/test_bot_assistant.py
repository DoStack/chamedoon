"""The housing bot's conversation (home/assistant.py): buttons first, the model only reads, the code asks, searches, saves and posts."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings

from ai.openrouter import ChatResult
from home import assistant
from home.botchat import handle_update
from home.models import HomeAlert, HomeBotMessage, HomeChannel, HomeChatState, HomeCityWaitlist, HomeListing, HomeSearchQuery, HomeSettings
from home_api.views import resolve_start
from support.models import SupportTicket
from tests.test_home_alerts import USER_ID, FakeBot, message, tap, turn_on
from tests.test_home_publish import ca_listing


def said(topic: str = "search", *, city: str = "", other_city: str = "", search: dict | None = None, post: dict | None = None, yes=None, done: bool = False, ack: str = "") -> ChatResult:
    """What the model answers: a JSON object, as review_completion returns it."""
    body = {"topic": topic, "yes": yes, "done": done, "city": city, "other_city": other_city, "search": search or {}, "post": post or {}, "ack": ack}
    return ChatResult(ok=True, text=json.dumps(body))


def press(data: str, username: str = "sara_t") -> dict:
    update = tap(data)
    update["callback_query"]["from"]["username"] = username
    return update


def from_user(text: str, username: str = "sara_t") -> dict:
    update = message(text)
    update["message"]["from"]["username"] = username
    return update


def toronto() -> HomeChannel:
    return HomeChannel.objects.get(city="Toronto", enabled=True)


class AssistantCase(TestCase):
    def setUp(self) -> None:
        turn_on()
        self.fake = FakeBot()
        for target in ("home.bot.call",):
            patcher = patch(target, self.fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.model = patch("home.assistant.review_completion").start()
        self.addCleanup(patch.stopall)

    def say(self, text: str, answer: ChatResult, **kwargs) -> str:
        self.model.return_value = answer
        handle_update(from_user(text, **kwargs))
        return self.fake.last_text()

    def press(self, data: str) -> str:
        handle_update(press(data))
        return self.fake.last_text()

    def urls(self) -> list[str]:
        return [button.get("url", "") for button in self.fake.buttons()]

    def callbacks(self) -> list[str]:
        return [button.get("callback_data", "") for button in self.fake.buttons()]


class Welcome(AssistantCase):
    def test_start_shows_role_buttons_and_no_persistent_keyboard(self) -> None:
        handle_update(message("/start"))
        (welcome,) = self.fake.sent()
        self.assertIn("سلام Sara", welcome["text"])
        self.assertNotIn("keyboard", welcome["reply_markup"])
        self.assertEqual(self.callbacks()[:2], ["as:go:seek", "as:go:own"])
        self.assertIn("startapp=home_src-bot-start", " ".join(self.urls()))
        self.assertNotIn("چمدون رو باز", welcome["text"])
        self.model.assert_not_called()
        self.assertEqual(resolve_start("home_src-bot-start")["kind"], "landing")

    @override_settings(TELEGRAM_MINI_APP_URL="https://chamedoon.example/app")
    def test_the_welcome_is_a_card_with_the_buttons(self) -> None:
        handle_update(message("/start"))
        (card,) = self.fake.sent("sendPhoto")
        self.assertEqual(card["photo"], "https://chamedoon.example/static/miniapp/bot/welcome.jpg")
        self.assertIn("دنبال خونه‌اید", card["caption"])
        self.assertEqual(card["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "as:go:seek")
        self.assertEqual(HomeBotMessage.objects.filter(direction="out", kind="welcome").count(), 1)

    def test_a_returning_person_loses_the_old_keyboard_silently(self) -> None:
        HomeChatState.objects.create(telegram_user_id=USER_ID)
        HomeChatState.objects.filter(telegram_user_id=USER_ID).update(updated_at=assistant.KEYBOARD_GONE - timedelta(days=3))
        handle_update(message("/start"))
        self.assertEqual(self.fake.sent()[0]["reply_markup"], {"remove_keyboard": True})
        self.fake.calls.clear()
        handle_update(message("/start"))  # seen now: no second removal
        self.assertNotIn("remove_keyboard", self.fake.sent()[0].get("reply_markup", {}))
        HomeChatState.objects.filter(telegram_user_id=USER_ID).update(updated_at=assistant.KEYBOARD_GONE - timedelta(days=3))
        self.fake.calls.clear()
        handle_update(message("/start"))
        self.assertEqual(self.fake.sent()[0]["reply_markup"], {"remove_keyboard": True})
        self.assertEqual(len(self.fake.sent("deleteMessage")), 1)

    def test_the_commands_open_their_mini_app_screens(self) -> None:
        for command, start in (("/alerts", "home_alerts"), ("/saved", "home_saved"), ("/mine", "home_mine"), ("/help", "home")):
            with self.subTest(command=command):
                handle_update(message(command))
                self.assertIn(f"startapp={start}", " ".join(self.urls()))
        self.assertEqual([command["command"] for command in assistant.COMMANDS], ["start", "search", "post", "alerts", "saved", "mine", "help", "stop"])
        opened = resolve_start("home_post_src-bot-post")
        self.assertEqual((opened["kind"], opened["path"], opened["src"]), ("page", "/post", "bot-post"))

    def test_off_topic_gets_one_fixed_answer_with_buttons(self) -> None:
        text = self.say("یه شعر برام بگو", said("other", ack="حتما!"))
        self.assertEqual(text, assistant.OFF_TOPIC)
        self.assertIn("as:go:seek", self.callbacks())
        self.assertIn("as:sup", self.callbacks())
        self.assertFalse(HomeSearchQuery.objects.exists())

    def test_how_to_questions_get_the_mini_app(self) -> None:
        text = self.say("آگهی ها رو چجوری ببینم", said("howto"))
        self.assertEqual(text, assistant.HOWTO)
        self.assertIn("startapp=home_src-bot-howto", " ".join(self.urls()))

    def test_model_off_or_broken_sends_people_to_the_mini_app(self) -> None:
        HomeSettings.objects.update(assistant_on=False)
        handle_update(message("اتاق تورنتو"))
        self.assertEqual(self.fake.last_text(), assistant.FALLBACK)
        self.assertIn("startapp=home", " ".join(self.urls()))
        self.model.assert_not_called()
        HomeSettings.objects.update(assistant_on=True)
        self.assertEqual(self.say("اتاق تورنتو", ChatResult(ok=True, text="not json")), assistant.FALLBACK)
        self.assertEqual(self.say("اتاق تورنتو", ChatResult(ok=False, error="down")), assistant.FALLBACK)

    def test_stickers_get_buttons_and_service_messages_get_nothing(self) -> None:
        sticker = message("")
        sticker["message"]["sticker"] = {"file_id": "s"}
        handle_update(sticker)
        self.assertEqual(self.fake.last_text(), assistant.NOT_TEXT)
        self.assertIn("as:go:seek", self.callbacks())
        before = len(self.fake.calls)
        service = message("")
        service["message"]["write_access_allowed"] = {"web_app_name": "app"}
        handle_update(service)
        self.assertEqual(len(self.fake.calls), before)

    def test_every_tap_is_logged(self) -> None:
        self.press("as:menu")
        tapped = HomeBotMessage.objects.get(direction="in", kind="button")
        self.assertEqual(tapped.text, "as:menu")
        self.assertIn("as:go:own", self.callbacks())

    def test_one_amount_is_the_most_they_pay(self) -> None:
        known = list(HomeChannel.objects.filter(enabled=True))
        self.assertEqual([assistant.clean({"search": {"min": 1200}}, known)["search"][key] for key in ("min", "max")], [None, 1200])
        self.assertEqual([assistant.clean({"search": {"min": 1500, "max": 900}}, known)["search"][key] for key in ("min", "max")], [900, 1500])
        for text in ("بالای ۱۰۰۰", "از ۱۰۰۰ به بالا", "حداقل ۱۰۰۰"):
            self.assertEqual([assistant.clean({"search": {"min": 1000}}, known, text)["search"][key] for key in ("min", "max")], [1000, None], text)

    def test_unknown_values_from_the_model_are_dropped(self) -> None:
        cleaned = assistant.clean(
            {"topic": "hack", "city": "Paris", "other_city": "<b>Paris</b>", "search": {"types": ["castle", "room"], "max": "-5", "gender": "x", "skip": ["max", "evil"]}, "post": {"phone": "+1 (647) 555-0142"}},
            list(HomeChannel.objects.filter(enabled=True)),
        )
        self.assertEqual(cleaned["topic"], "other")
        self.assertIsNone(cleaned["city"])
        self.assertEqual(cleaned["other_city"], "bParis/b")
        self.assertEqual(cleaned["search"]["types"], ["room"])
        self.assertIsNone(cleaned["search"]["max"])
        self.assertEqual(cleaned["search"]["gender"], "")
        self.assertEqual(cleaned["search"]["skip"], ["max"])
        self.assertEqual(cleaned["post"]["phone"], "+16475550142")


class Search(AssistantCase):
    def test_city_type_budget_by_buttons_then_results_then_an_alert(self) -> None:
        cheap = ca_listing(1, price_amount=950)
        ca_listing(2, price_amount=2500)
        handle_update(message("/start"))
        text = self.press("as:go:seek")
        self.assertIn("کدوم شهر", text)
        self.assertIn(f"as:c:{toronto().pk}", self.callbacks())
        text = self.press(f"as:c:{toronto().pk}")
        self.assertIn("چی می‌خواید", text)
        self.assertEqual(self.callbacks(), ["as:t:room", "as:t:studio", "as:t:apartment", "as:t:any"])
        text = self.press("as:t:any")
        self.assertIn("ماهی تا چقدر", text)
        self.assertIn("as:b:1000", self.callbacks())
        text = self.press("as:b:1000")
        self.assertIn("۱ تا آگهی", text)
        self.model.assert_not_called()
        query = HomeSearchQuery.objects.get()
        self.assertEqual((query.city, query.results_count), ("Toronto", 1))
        self.assertEqual(self.urls()[0], f"https://t.me/chamedoon_home_bot?startapp=home_q{query.pk}_src-bot-res")
        opened = resolve_start(f"home_q{query.pk}_src-bot-res")
        self.assertEqual((opened["kind"], opened["city_slug"]), ("city", "toronto"))
        self.assertEqual(opened["path"], "/?city=toronto&max=1000")
        self.assertIn("as:al", self.callbacks())
        text = self.press("as:al")
        alert = HomeAlert.objects.get()
        self.assertEqual((alert.city, alert.max_price, alert.delivery), ("Toronto", Decimal("1000"), "now"))
        self.assertIn("خبرتون می‌کنم", text)
        self.assertTrue(cheap.pk)
        kinds = list(HomeBotMessage.objects.filter(direction="out").values_list("kind", flat=True))
        for kind in ("welcome", "ask_city", "ask_type", "ask_budget", "results", "alert_saved"):
            self.assertIn(kind, kinds)

    def test_typed_search_asks_only_what_is_missing_and_a_typed_yes_saves(self) -> None:
        ca_listing(1, price_amount=950)
        text = self.say("سلام، یه خونه اجاره‌ای می‌خوام", said("search", ack="حتماً"))
        self.assertIn("کدوم شهر", text)
        self.assertEqual(len(self.fake.sent()), 1)
        text = self.say("تورنتو، تا ۱۰۰۰، فرقی نداره", said("search", city="Toronto", search={"max": 1000, "skip": ["types", "areas", "move"]}))
        self.assertIn("۱ تا آگهی", text)
        self.say("آره حتماً", said("search", yes=True))
        self.assertEqual(HomeAlert.objects.get().city, "Toronto")

    def test_the_city_is_asked_again_with_buttons(self) -> None:
        self.say("اتاق می‌خوام", said("search", search={"types": ["room"]}))
        text = self.say("فرقی نداره", said("search", search={"skip": ["max", "areas", "move"]}))
        self.assertIn("کدوم شهر", text)
        self.assertIn(f"as:c:{toronto().pk}", self.callbacks())

    def test_a_city_we_do_not_have_goes_on_the_waitlist(self) -> None:
        text = self.say("دنبال اتاق توی دورتموند", said("search", other_city="Dortmund", search={"types": ["room"]}))
        self.assertIn("Dortmund", text)
        self.assertIn("هنوز توی چمدون نیست", text)
        self.assertEqual(HomeCityWaitlist.objects.get().city_name, "Dortmund")
        self.assertFalse(HomeSearchQuery.objects.exists())
        # «🌍 شهرم اینجا نیست» then a typed name: ours goes on, without the model.
        self.press("as:c:other")
        text = self.say("Toronto", said("other"))
        self.assertIn("ماهی تا چقدر", text)

    def test_areas_and_dates_reach_the_mini_app(self) -> None:
        self.say("خونه", said("search"))
        self.say("اتاق تورنتو نورث یورک تا ۱۲۰۰ از اول دسامبر", said("search", city="Toronto", search={"types": ["room"], "max": 1200, "areas": ["North York"], "move": "2026-12-01"}))
        path = resolve_start(f"home_q{HomeSearchQuery.objects.get().pk}")["path"]
        self.assertEqual(path, "/?city=toronto&types=room&max=1200&areas=north+york&move=2026-12-01")
        self.assertIn("الان چیزی با این شرایط نیست", self.fake.last_text())

    def test_no_thanks_keeps_quiet(self) -> None:
        self.say("خونه", said("search"))
        self.say("تورنتو، بقیه فرقی نداره", said("search", city="Toronto", search={"skip": ["max", "types", "areas", "move"]}))
        self.assertIn("باشه", self.say("نه", said("search", yes=False)))
        self.assertFalse(HomeAlert.objects.exists())

    def test_a_channel_alert_link_starts_the_button_setup(self) -> None:
        handle_update(message("/start alert_home_ca_toronto"))
        text = self.fake.last_text()
        self.assertIn("گوش به زنگ", text)
        self.assertIn("تورنتو", text)
        self.assertTrue(all(data.startswith(("al:", "mn")) for data in self.callbacks()))
        self.assertEqual(HomeAlert.objects.get().city, "Toronto")

    def test_a_bad_query_link_is_a_normal_open(self) -> None:
        self.assertTrue(resolve_start("home_q999999")["malformed"])


class Roles(AssistantCase):
    def test_looking_for_a_home_never_lands_in_the_post_flow(self) -> None:
        text = self.say("دنبال اتاقم", said("post", city="Toronto", post={"kind": "wanted", "property_type": "room"}))
        self.assertIn("دنبال خونه می‌گردید، یا آگهی دارید", text)
        self.assertEqual(self.callbacks(), ["as:go:seek", "as:go:own", "as:go:want"])
        text = self.press("as:go:seek")
        self.assertIn("چی می‌خواید", text)  # Toronto was kept from the first message
        self.assertFalse(HomeListing.objects.exists())

    def test_have_a_place_offers_the_mini_app_or_writing_here(self) -> None:
        text = self.press("as:go:own")
        self.assertIn("۲ دقیقه", text)
        self.assertIn("startapp=home_post_src-bot-post", " ".join(self.urls()))
        self.assertIn("as:w", self.callbacks())
        self.assertIn("متن آگهی", self.press("as:w"))


class Support(AssistantCase):
    def test_support_link_takes_one_message_as_a_ticket(self) -> None:
        handle_update(message("/start support"))
        self.assertEqual(self.fake.last_text(), assistant.SUPPORT)
        text = self.say("آگهی من منتشر نشد", said("other"))
        ticket = SupportTicket.objects.get()
        self.assertEqual(ticket.subject, "OTHER")
        self.assertIn("شماره‌ی پیگیری", text)
        self.model.assert_not_called()


class Posting(AssistantCase):
    DETAILS = {"kind": "offer", "property_type": "room", "price": 850, "area": "Côte-des-Neiges", "available_from": "2027-01-01", "roommate_gender": "female", "description": "یک اتاق روشن نزدیک مترو، قبوض با صاحبخانه، فقط خانم."}

    def test_a_post_from_words_to_the_mini_app_and_the_channel(self) -> None:
        text = self.say("می‌خوام اتاقمو اجاره بدم", said("post", post={"kind": "offer"}))
        self.assertIn("startapp=home_post_src-bot-post", " ".join(self.urls()))
        self.press("as:w")
        text = self.say("مونترال کوت‌دنژ ۸۵۰ از ژانویه فقط خانم", said("post", city="Montreal", post=self.DETAILS))
        self.assertIn("عکس", text)
        self.assertEqual(self.callbacks(), ["as:np"])
        text = self.press("as:np")
        self.assertIn("پیش‌نمایش", text)
        self.assertIn("۸۵۰", text)
        self.assertEqual(self.callbacks(), ["as:send", "as:x"])
        self.press("as:send")
        listing = HomeListing.objects.get()
        self.assertEqual((listing.city, listing.property_type, listing.price_amount, listing.contact_telegram), ("Montreal", "room", Decimal("850"), "sara_t"))
        self.assertIn("ثبت شد", self.fake.last_text())
        # The same button twice posts nothing new.
        self.press("as:send")
        self.assertEqual(HomeListing.objects.count(), 1)
        # A correction right after posting is not a second post.
        text = self.say("مبله هم هست", said("post", post={"furnished": "yes"}))
        self.assertIn("ویرایش", text)
        self.assertIn("startapp=home_mine_src-bot-edit", " ".join(self.urls()))
        self.assertEqual(HomeListing.objects.count(), 1)
        # Published: the poster hears it once, with the post's link.
        montreal = HomeChannel.objects.get(city="Montreal")
        assistant.tell_published(listing, montreal, [55])
        assistant.tell_published(listing, montreal, [56])
        told = [payload for payload in self.fake.sent() if "پست شد" in payload["text"]]
        self.assertEqual(len(told), 1)
        self.assertEqual(self.fake.buttons(told[0])[0]["url"], f"https://t.me/{montreal.username}/55")

    def test_a_pasted_ad_skips_the_questions_and_cancel_is_a_button(self) -> None:
        ad = "اتاق مبله در مونترال کوت‌دنژ، نزدیک مترو، قبوض با صاحبخانه، فقط خانم، از اول ژانویه، ماهی ۸۵۰ دلار. " * 2
        text = self.say(ad, said("post", city="Montreal", post=self.DETAILS))
        self.assertIn("عکس", text)
        self.press("as:np")
        text = self.press("as:x")
        self.assertIn("نفرستادم", text)
        self.assertFalse(HomeListing.objects.exists())

    def test_typed_yes_sends_and_a_correction_shows_the_preview_again(self) -> None:
        details = {"kind": "offer", "property_type": "studio", "price": 1500, "description": "استودیوی مبله در مرکز شهر، نزدیک مترو و دانشگاه."}
        self.say("آگهی", said("post"))
        self.say("استودیو تورنتو ۱۵۰۰", said("post", city="Toronto", post=details))
        self.say("عکس ندارم", said("post", done=True))
        text = self.say("قیمت ۱۴۰۰ باشه", said("post", post={"price": 1400}))
        self.assertIn("۱٬۴۰۰", text)
        self.say("بفرستید", said("post", yes=True))
        self.assertEqual(HomeListing.objects.get().price_amount, Decimal("1400"))

    def test_missing_type_is_a_button(self) -> None:
        self.say("آگهی", said("post"))
        text = self.say("تورنتو ۷۰۰ دلار نزدیک مترو، قبوض با صاحبخانه", said("post", city="Toronto", post={"kind": "offer", "price": 700, "description": "نزدیک مترو، قبوض با صاحبخانه."}))
        self.assertIn("چه جور جاییه", text)
        self.assertIn("as:pt:room", self.callbacks())
        self.assertIn("عکس", self.press("as:pt:room"))

    def test_without_a_username_a_phone_is_asked(self) -> None:
        details = {"kind": "offer", "property_type": "room", "price": 700, "description": "اتاق مبله در خانه‌ی دانشجویی، قبوض با صاحبخانه."}
        self.say("آگهی", said("post"), username="")
        text = self.say("اتاق تورنتو ۷۰۰", said("post", city="Toronto", post=details), username="")
        self.assertIn("شماره تماس", text)

    def test_the_join_gate_has_a_button_that_checks(self) -> None:
        HomeSettings.objects.update(join_gate_poster=True)
        details = {"kind": "offer", "property_type": "room", "price": 700, "description": "اتاق مبله در خانه‌ی دانشجویی، قبوض با صاحبخانه."}
        not_member = {"chats": [{"title": "چمدون - خانه | تورنتو", "join_url": "https://t.me/chamedoon_toronto_khane"}], "gate": "not_member"}
        self.say("آگهی", said("post"))
        with patch("home.gate.join_check", return_value=not_member):
            text = self.say("اتاق تورنتو ۷۰۰", said("post", city="Toronto", post=details))
            self.assertIn("عضو کانال چمدون", text)
            self.assertNotIn("بنویسید «عضو شدم»", text)
            self.assertEqual(self.urls()[0], "https://t.me/chamedoon_toronto_khane")
            self.assertIn("as:j", self.callbacks())
            self.press("as:j")
            told = self.fake.sent("answerCallbackQuery")[-1]
            self.assertTrue(told["show_alert"])
            self.assertIn("هنوز عضو", told["text"])
        with patch("home.gate.join_check", return_value={"chats": [], "gate": "member"}):
            text = self.say("عضو شدم", said("hello"))
        self.assertIn("عضویتتون تأیید شد", text)
        self.assertIn("عکس", text)
        self.assertFalse(HomeListing.objects.exists())
        self.assertEqual(HomeBotMessage.objects.filter(kind="gate_ok").count(), 1)
        self.assertEqual(HomeBotMessage.objects.filter(kind="gate_no").count(), 1)

    def test_photos_are_kept_while_posting_and_a_stray_photo_is_asked_about(self) -> None:
        photo = message("")
        photo["message"]["photo"] = [{"file_id": "small"}, {"file_id": "big"}]
        handle_update(photo)
        self.assertIn("برای آگهیه", self.fake.last_text())
        self.assertIn("as:w", self.callbacks())
        self.press("as:w")
        album = [dict(photo["message"], media_group_id="g1", photo=[{"file_id": f"p{n}"}]) for n in range(3)]
        for item in album:
            handle_update({"update_id": 3, "message": item})
        self.assertEqual(HomeChatState.objects.get(telegram_user_id=USER_ID).data["photos"], ["big", "p0", "p1", "p2"])
        self.assertEqual(sum("📸 رسید" in payload["text"] for payload in self.fake.sent()), 1)
        self.assertEqual(self.callbacks(), ["as:pd"])


class Report(AssistantCase):
    def test_the_report_counts_starts_taps_and_screens(self) -> None:
        handle_update(message("/start"))
        self.press("as:go:seek")
        handle_update(message("/start", user_id=USER_ID + 1))
        out = StringIO()
        call_command("bot_ux_report", "--days", "2", "--json", stdout=out)
        result = json.loads(out.getvalue())
        now = result["now"]
        self.assertEqual(now["starters"], 2)
        self.assertEqual(now["start_only_pct"], 50.0)
        self.assertEqual(now["engaged_pct"], 50.0)
        self.assertEqual(now["detail"]["taps"], {"as:go:seek": 1})
        self.assertEqual(result["baseline"]["starters"], 72)
        text = StringIO()
        call_command("bot_ux_report", "--days", "2", stdout=text)
        self.assertIn("فقط /start", text.getvalue())


class DoorCommand(AssistantCase):
    def test_dry_run_calls_nothing_and_apply_sets_the_menu_and_removes_keyboards(self) -> None:
        HomeChatState.objects.create(telegram_user_id=111)
        HomeChatState.objects.create(telegram_user_id=222)
        out = StringIO()
        call_command("home_bot_door", "--url", "https://chamedoon.example/app/home/", "--keyboards", stdout=out)
        self.assertEqual(self.fake.calls, [])
        self.assertIn("for 2 people", out.getvalue())
        call_command("home_bot_door", "--url", "https://chamedoon.example/app/home/", "--keyboards", "--only", "222", "--apply", stdout=out)
        menu = self.fake.sent("setChatMenuButton")[0]["menu_button"]
        self.assertEqual((menu["type"], menu["text"], menu["web_app"]["url"]), ("web_app", "آگهی‌های خونه", "https://chamedoon.example/app/home/"))
        self.assertEqual(self.fake.sent("setMyCommands")[0]["commands"], assistant.COMMANDS)
        from home.management.commands import home_bot_door

        self.assertEqual(self.fake.sent("setMyDescription")[0]["description"], home_bot_door.DESCRIPTION)
        self.assertLessEqual(len(home_bot_door.DESCRIPTION), 512)
        self.assertLessEqual(len(home_bot_door.SHORT_DESCRIPTION), 120)
        self.assertEqual([payload["chat_id"] for payload in self.fake.sent()], [222])
        self.assertEqual(len(self.fake.sent("deleteMessage")), 1)
        self.assertIn("removed for 1 of 1", out.getvalue())


class PriceCheck(AssistantCase):
    """«سنجش قیمت» in the bot: the label in result lines, «💰 فقط قیمت پایین» on results, the comparison in the post preview."""

    LOW = {"label": "low", "typical": 1100, "lo": 950, "hi": 1250, "min": 700, "max": 1500, "pct": 10, "n": 30, "scope": "area"}

    def test_results_show_labels_and_filter_to_low_prices(self) -> None:
        cheap = ca_listing(1, price_amount=850)
        ca_listing(2, price_amount=950)
        HomeListing.objects.filter(pk=cheap.pk).update(price_eval=self.LOW)
        handle_update(message("/start"))
        self.press("as:go:seek")
        self.press(f"as:c:{toronto().pk}")
        self.press("as:t:any")
        text = self.press("as:b:1000")
        self.assertIn("۲ تا آگهی", text)
        self.assertIn("🟢 قیمت پایین", text)
        self.assertIn("as:dl:low", self.callbacks())
        text = self.press("as:dl:low")
        self.assertIn("۱ تا آگهی", text)
        self.assertIn("فقط قیمت پایین", text)
        self.assertIn("as:dl:all", self.callbacks())
        query = HomeSearchQuery.objects.latest("pk")
        self.assertEqual(resolve_start(f"home_q{query.pk}")["path"], "/?city=toronto&max=1000&deal=low")
        self.assertIn("results_deal", HomeBotMessage.objects.filter(direction="out").values_list("kind", flat=True))
        text = self.press("as:dl:all")
        self.assertIn("۲ تا آگهی", text)

    def test_high_is_never_in_a_result_line(self) -> None:
        listing = ca_listing(1, price_amount=950)
        HomeListing.objects.filter(pk=listing.pk).update(price_eval={**self.LOW, "label": "high"})
        listing.refresh_from_db()
        self.assertNotIn("بالا", assistant.result_line(1, listing))

    def test_the_post_preview_compares_the_price_and_never_blocks(self) -> None:
        quote = {**self.LOW, "label": "high", "diff_pct": 12, "area_fa": "کوت‌دنژ"}
        with patch("home.pricing.quote", return_value=quote):
            self.say("آگهی", said("post"))
            self.say("مونترال کوت‌دنژ ۸۵۰", said("post", city="Montreal", post=Posting.DETAILS))
            text = self.press("as:np")
        self.assertIn("۱۲٪ از میانگین مشابه‌ها در کوت‌دنژ بالاتره", text)
        self.assertIn("بازه‌ی منصفانه", text)
        self.assertEqual(self.callbacks(), ["as:send", "as:x"])
        with patch("home.pricing.quote", side_effect=RuntimeError("boom")):
            self.assertEqual(assistant.price_compare_line({"price": 850, "property_type": "room"}, HomeChannel.objects.get(city="Montreal")), "")
