"""One door to the model the outreach agent thinks and writes with.

`OutreachSettings.agent_model` may name a model that reasons before it answers, and that reasoning counts toward
`max_tokens`. With the caps sized for the free models (200 for an intent) Claude Opus 5.5 was cut off before its
answer in 160 of 175 calls, and every waiting turn asked again each minute (2026-12-17). So the chosen model gets its
own room and time, gets one try per question, and the server default answers whatever it leaves unfinished.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from django.core.cache import cache

from outreach import conf

if TYPE_CHECKING:
    from ai.openrouter import ChatResult

logger = logging.getLogger(__name__)

# Measured on 52 real chats, 2026-12-17: at most 376 tokens for an intent, 878 for a reply, 1 to 7 seconds.
ROOM_TOKENS = 2000
# The worker gives up on a reply after 55 seconds, and the default model may still have to answer.
TIMEOUT_SECONDS = 20
# A normal day is about 40 calls. Whatever asks more than this is a loop: the default model takes over. The count is
# kept per web process.
HOURLY_CALLS = 20
DAILY_CALLS = 100


def _complete_answer(result: ChatResult) -> bool:
    """False for an empty answer and for one cut off at the token cap (the router returns that as a success)."""
    choices = (result.raw or {}).get("choices")
    first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    return bool(result) and first.get("finish_reason") != "length"


def _within_budget() -> bool:
    for name, limit, seconds in (("hour", HOURLY_CALLS, 3600), ("day", DAILY_CALLS, 86400)):
        key = f"outreach_agent_model_calls_{name}"
        cache.add(key, 0, seconds)
        try:
            calls = cache.incr(key)
        except ValueError:
            # The count expired between the two lines: a new window starts with this call.
            cache.set(key, 1, seconds)
            calls = 1
        if calls > limit:
            logger.warning("outreach_agent_model_budget window=%s limit=%s", name, limit)
            return False
    return True


def ask(
    prompt: str,
    *,
    system: str,
    temperature: float,
    max_tokens: int,
    usable: Callable[[str], bool] | None = None,
    first_try: bool = True,
    fallback: bool = True,
) -> ChatResult:
    """The chosen model's answer, or the server default's when it fails, is cut off or is not `usable`.

    `max_tokens` is the cap for the default model. Pass `first_try=False` for a question that already failed once: it
    goes straight to the default model. `fallback=False`: the caller has its own fallback, so a failed or missing chosen
    model returns a failed result and the server default is never asked.
    """
    from ai.openrouter import ChatResult, complete

    chosen = conf.row().agent_model.strip()
    if chosen and first_try and _within_budget():
        result = complete(
            prompt, system=system, model=chosen, temperature=temperature, max_tokens=max(max_tokens, ROOM_TOKENS), timeout=TIMEOUT_SECONDS
        )
        if _complete_answer(result) and (usable is None or usable(result.text)):
            return result
        logger.warning("outreach_agent_model_fallback model=%s error=%s", chosen, (result.error or "cut off or unusable")[:200])
        if not fallback:
            return ChatResult(ok=False, error=(result.error or "cut off or unusable")[:200])
    if not fallback:
        return ChatResult(ok=False, error="no chosen model or over its budget")
    return complete(prompt, system=system, model=None, temperature=temperature, max_tokens=max_tokens)
