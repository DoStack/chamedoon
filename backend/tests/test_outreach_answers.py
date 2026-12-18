"""Opus writes the answers to questions (design 2026-12-17): the checks, the fallback to v2, and what stays as it was."""

from __future__ import annotations

import json
from unittest.mock import patch

from django.core.cache import cache
from django.test import override_settings

from ai.openrouter import ChatResult
from home.models import HomeAlert, HomeChannel
from outreach import answers, facts, v2
from outreach.models import OutreachSettings, OutreachTurn
from tests.test_outreach_agent import AgentTestCase
from tests.test_outreach_v2 import V2Case, agent_sent

CHOSEN = "chamedoon-agent"
GOOD = "نه، فقط مونترال نیست؛ چمدون برای ایرانی‌های کانادا و آلمان کار می‌کنه."


def fake_model(reply: dict | str | ChatResult, intent: str = "other", **extra):
    """The classify call gets an intent; the answer writer gets `reply`."""
    writer_calls: list[dict] = []

    def complete(prompt, *, system="", **kwargs):
        if system == facts.SYSTEM:
            writer_calls.append({"prompt": prompt, **kwargs})
            if isinstance(reply, ChatResult):
                return reply
            return ChatResult(ok=True, text=reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False), model="m", raw={"choices": [{"finish_reason": "stop"}]})
        payload = {"intent": intent, "listing": None, "budget": None, "field": None, "value": None, "phone": None, **extra}
        return ChatResult(ok=True, text=json.dumps(payload), model="m", raw={"choices": [{"finish_reason": "stop"}]})

    return patch("ai.openrouter.complete", side_effect=complete), writer_calls


@override_settings(OUTREACH_V2="replies")
class AnswersCase(V2Case):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        OutreachSettings.objects.update_or_create(pk=1, defaults={"agent_enabled": True, "auto_queue": True, "agent_model": CHOSEN, "opus_answers": True})
        notice = patch("outreach.v2.tell_mohammad")
        self.told = notice.start()
        self.addCleanup(notice.stop)

    def ask(self, text: str, reply, intent: str = "other", **extra):
        mocked, calls = fake_model(reply, intent, **extra)
        self.counter += 1
        self.say(text, self.counter)
        with mocked:
            handed = self.answer(with_intro=True)
        if handed is not None:
            agent_sent(handed)
        return (handed or {}).get("text"), calls


class OpusAnswerTests(AnswersCase):
    def test_a_question_gets_the_model_text(self) -> None:
        text, calls = self.ask("این بات فقط برای برلین هست؟", {"reply": GOOD, "covered": True})
        self.assertEqual(text, GOOD)
        self.assertEqual(len(calls), 1)
        turn = OutreachTurn.objects.filter(direction="in").latest("pk")
        self.assertTrue(turn.action_detail.get("opus"))
        self.told.assert_not_called()

    def test_the_prompt_holds_facts_role_listing_history_draft_and_links(self) -> None:
        _, calls = self.ask("این بات فقط برای برلین هست؟", {"reply": GOOD, "covered": True})
        prompt = calls[0]["prompt"]
        for part in ("<facts>", "<role>poster</role>", "<listing>", "<history>", "<now>", "<draft>", "{link1}", "{link2}"):
            self.assertIn(part, prompt)
        self.assertIn("این بات فقط برای برلین هست؟", prompt)
        self.assertNotIn("http", prompt.split("<draft>")[1])

    def test_link_tokens_become_the_real_links(self) -> None:
        text, _ = self.ask("چطوری آگهیم رو ببینم؟", {"reply": "از این لینک باز می‌شه:\n{link1}", "covered": True})
        self.assertIn("https://", text)
        self.assertNotIn("{link", text)
        self.assertIn("startapp=", text)

    def test_not_covered_tells_mohammad(self) -> None:
        text, _ = self.ask("شما چند نفرید؟", {"reply": "این رو دقیق نمی‌دونم.", "covered": False})
        self.assertEqual(text, "این رو دقیق نمی‌دونم.")
        self.told.assert_called_once()
        self.assertIn("FYI", self.told.call_args.args[0])

    def test_a_poster_gets_only_their_own_views(self) -> None:
        _, calls = self.ask("چند نفر آگهی منو دیدن؟ بازدید چقدره؟", {"reply": GOOD, "covered": True})
        self.assertIn("<stats>", calls[0]["prompt"])


class FallbackTests(AnswersCase):
    def assert_falls_back(self, reply) -> None:
        text, calls = self.ask("این بات فقط برای برلین هست؟", reply)
        self.assertEqual(len(calls), 1)
        self.assertIn(v2.UNKNOWN_POSTER, text)
        # v2's own FYI is the one that goes, exactly as today.
        self.told.assert_called_once()

    def test_not_json(self) -> None:
        self.assert_falls_back("نه فقط مونترال نیست")

    def test_unknown_token(self) -> None:
        self.assert_falls_back({"reply": "ببینید: {link9}", "covered": True})

    def test_a_url_the_model_wrote(self) -> None:
        self.assert_falls_back({"reply": "ببینید https://evil.example/x", "covered": True})

    def test_a_handle_that_is_not_ours(self) -> None:
        self.assert_falls_back({"reply": "به @someone_else پیام بدید.", "covered": True})

    def test_a_number_the_input_never_had(self) -> None:
        self.assert_falls_back({"reply": "ما ۷۷۷ تا آگهی داریم.", "covered": True})

    def test_more_than_four_lines(self) -> None:
        self.assert_falls_back({"reply": "\n".join(["خط"] * 5), "covered": True})

    def test_empty_reply(self) -> None:
        self.assert_falls_back({"reply": "", "covered": True})

    def test_missing_covered(self) -> None:
        self.assert_falls_back({"reply": GOOD})

    def test_the_guard_refuses_it(self) -> None:
        self.assert_falls_back({"reply": "به تیم میگم بررسی کنه.", "covered": True})

    def test_the_model_is_down(self) -> None:
        self.assert_falls_back(ChatResult(ok=False, error="timed out"))

    def test_no_chosen_model_never_asks_the_default(self) -> None:
        OutreachSettings.objects.update(agent_model="")
        text, calls = self.ask("این بات فقط برای برلین هست؟", {"reply": GOOD, "covered": True})
        self.assertEqual(calls, [])
        self.assertIn(v2.UNKNOWN_POSTER, text)


class UnchangedTests(AnswersCase):
    def test_switch_off_is_todays_behaviour(self) -> None:
        OutreachSettings.objects.update(opus_answers=False)
        text, calls = self.ask("این بات فقط برای برلین هست؟", {"reply": GOOD, "covered": True})
        self.assertEqual(calls, [])
        self.assertIn(v2.UNKNOWN_POSTER, text)

    def test_thanks_is_untouched(self) -> None:
        text, calls = self.ask("ممنون", {"reply": GOOD, "covered": True}, intent="thanks")
        self.assertEqual(calls, [])
        self.assertEqual(text, "خواهش می‌کنم.")

    def test_a_removal_with_a_question_is_untouched(self) -> None:
        text, calls = self.ask("آگهیم رو بردارید؟", {"reply": GOOD, "covered": True}, intent="remove")
        self.assertEqual(calls, [])
        self.assertIn("برداشتیم", text)

    def test_the_side_effect_still_happens_with_the_model_text(self) -> None:
        wanted = self.seeker_chat()
        text, calls = self.ask("تا ۷۰۰ هست، بالاتر هم دارید؟", {"reply": GOOD, "covered": True}, intent="budget", budget=700)
        self.assertEqual(len(calls), 1)
        self.assertEqual(text, GOOD)
        self.assertEqual(HomeAlert.objects.get(wanted_listing=wanted).max_price, 700)


class VerifyTests(AgentTestCase):
    LINKS = {"link1": ("their own ad", "https://t.me/chamedoon_home_bot/app?startapp=x")}

    def verify(self, reply: str, prompt: str = "14 روز ۲۱") -> str | None:
        return answers.verify(reply, True, prompt + facts.FACTS, self.LINKS)

    def test_persian_digits_match_the_same_number(self) -> None:
        self.assertIsNotNone(self.verify("بعد از ۱۴ روز برداشته می‌شه."))

    def test_a_channel_from_the_fact_sheet_and_our_bot_pass(self) -> None:
        self.assertIsNotNone(self.verify("کانال @chamedoon_berlin_khane و ربات @chamedoon_home_bot"))
        self.assertIsNone(self.verify("کانال @chamedoon_paris_khane"))

    def test_the_link_gets_a_space_and_loses_trailing_punctuation(self) -> None:
        text = self.verify("اینجاست{link1}،")
        self.assertEqual(text, "اینجاست " + self.LINKS["link1"][1])
