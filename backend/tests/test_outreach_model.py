"""The agent's own model: room to finish, one try per question, the server default for the rest (2026-12-17)."""

from __future__ import annotations

import json
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from ai.openrouter import ChatResult
from outreach import agent, guide, model, writer
from outreach.models import OutreachConversation, OutreachSettings, OutreachTurn, TurnStatus
from tests.test_outreach_agent import AgentTestCase

CHOSEN = "chamedoon-agent"
ANSWER = json.dumps({"intent": "available", "listing": "L1"})


def said(text: str, finish: str = "stop") -> ChatResult:
    return ChatResult(ok=bool(text), text=text, model="m", error="" if text else "Empty model response.", raw={"choices": [{"finish_reason": finish}]})


def replies(*results: ChatResult):
    return patch("ai.openrouter.complete", side_effect=list(results))


def models(mocked) -> list[str | None]:
    return [call.kwargs["model"] for call in mocked.call_args_list]


class ChosenModelCase(TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.addCleanup(cache.clear)
        OutreachSettings.objects.update_or_create(pk=1, defaults={"agent_model": CHOSEN})


class AskTests(ChosenModelCase):
    def ask(self, **extra) -> ChatResult:
        return model.ask("q", system="s", temperature=0, max_tokens=200, **extra)

    def test_the_chosen_model_gets_room_and_a_time_limit(self) -> None:
        with replies(said(ANSWER)) as mocked:
            self.assertEqual(self.ask().text, ANSWER)
        self.assertEqual(models(mocked), [CHOSEN])
        self.assertEqual(mocked.call_args.kwargs["max_tokens"], model.ROOM_TOKENS)
        self.assertEqual(mocked.call_args.kwargs["timeout"], model.TIMEOUT_SECONDS)

    def test_empty_cut_off_failed_or_unusable_goes_to_the_default_model_once(self) -> None:
        for bad in (said("", "length"), said("half an ans", "length"), ChatResult(ok=False, error="timed out"), said("no json")):
            with self.subTest(bad=bad), replies(bad, said(ANSWER)) as mocked:
                self.assertEqual(self.ask(usable=lambda text: text.startswith("{")).text, ANSWER)
                self.assertEqual(models(mocked), [CHOSEN, None])
                self.assertEqual(mocked.call_args.kwargs["max_tokens"], 200)

    def test_without_a_chosen_model_nothing_changes(self) -> None:
        OutreachSettings.objects.update(agent_model="")
        with replies(said("", "length")) as mocked:
            self.assertFalse(self.ask())
        self.assertEqual(models(mocked), [None])
        self.assertEqual(mocked.call_args.kwargs["max_tokens"], 200)

    def test_a_loop_runs_out_of_calls_by_hour_and_by_day(self) -> None:
        for name in ("HOURLY_CALLS", "DAILY_CALLS"):
            cache.clear()
            with self.subTest(limit=name), patch.object(model, name, 2), patch("ai.openrouter.complete", return_value=said(ANSWER)) as mocked:
                for _ in range(4):
                    self.ask()
                self.assertEqual(models(mocked), [CHOSEN, CHOSEN, None, None])

    def test_the_guide_asks_through_the_same_door(self) -> None:
        with replies(said("", "length"), said('{"ask": true}')) as mocked:
            self.assertTrue(guide.is_question("قیمتش چنده؟"))
        self.assertEqual(models(mocked), [CHOSEN, None])


class WriterRoomTests(ChosenModelCase):
    # «Writer» in the class name: conftest mocks the writer everywhere else.
    def test_the_writer_never_uses_a_cut_off_text(self) -> None:
        draft = "آگهی‌تون تمدید شد، ممنون."
        with replies(said("آگهی‌تون تمدید", "length"), said("آگهی‌تون رو تمدید کردم، ممنون.")):
            self.assertEqual(writer.rewrite(draft), "آگهی‌تون رو تمدید کردم، ممنون.")


class WaitingTurnTests(AgentTestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        OutreachSettings.objects.update(agent_model=CHOSEN)

    def test_a_turn_still_waiting_asks_only_the_default_model_again(self) -> None:
        self.say("سلام، هنوز موجوده")
        with patch("ai.openrouter.complete", return_value=said("", "length")) as mocked:
            for _ in range(3):
                self.assertIsNone(agent.next_reply("niloofar"))
        self.assertEqual(models(mocked), [CHOSEN, None, None, None])
        self.assertEqual(OutreachTurn.objects.get().status, TurnStatus.PENDING)

    def test_the_default_model_answers_a_waiting_turn(self) -> None:
        self.say("سلام، هنوز موجوده")
        OutreachConversation.objects.update(model_down_since=timezone.now())
        with patch("ai.openrouter.complete", return_value=said(ANSWER)) as mocked:
            self.assertIsNotNone(agent.next_reply("niloofar"))
        self.assertIsNone(models(mocked)[0])
        self.assertIsNone(OutreachConversation.objects.get().model_down_since)
