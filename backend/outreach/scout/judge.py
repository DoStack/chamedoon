"""Step 2, judge: one read-only look at a candidate by the chamedoon-agent model. No fallback to any other model, ever."""

from __future__ import annotations

import json
import re
from datetime import datetime

from django.utils import timezone

from ai import openrouter
from outreach.models import CandidateState, OutreachSettings, SourceCandidate
from outreach.scout import caps, cities
from outreach.scout.prompts import JUDGE_SYSTEM, JUDGE_TEMPLATE

MAX_TOKENS = 3000  # the answer is one small JSON object; the cap bug of #428 was a 200-token limit that cut it off
TIMEOUT = 120
MESSAGE_CHARS = 400
FIELDS = ("housing_share", "city_match", "persian_share", "posts_per_day", "last_post_age_days", "realtor_spam_share", "readable_without_join", "pass", "reason")
SHARES = ("housing_share", "persian_share", "realtor_spam_share")
NUMBERS = ("posts_per_day", "last_post_age_days")


class JudgeError(Exception):
    """The endpoint failed or answered nothing usable: the scout pauses and logs, it does not guess."""


def parse(text: str) -> dict:
    """The verdict from the model's answer, or ValueError when it is not a complete verdict."""
    match = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not match:
        raise ValueError("no JSON object in the answer")
    data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError("answer is not an object")
    missing = [key for key in FIELDS if key not in data]
    if missing:
        raise ValueError("missing: " + ",".join(missing))
    if not isinstance(data["pass"], bool) or not isinstance(data["city_match"], bool) or not isinstance(data["readable_without_join"], bool):
        raise ValueError("pass, city_match and readable_without_join must be true or false")
    for key in SHARES:
        value = data[key]
        if value is not None and not (isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1):
            raise ValueError(f"{key} must be 0 to 1 or null")
    for key in NUMBERS:
        value = data[key]
        if value is not None and not (isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0):
            raise ValueError(f"{key} must be a number >= 0 or null")
    if not isinstance(data["reason"], str) or not data["reason"].strip():
        raise ValueError("reason is empty")
    data["reason"] = data["reason"].strip()[:300]
    return data


def _line(item: dict) -> str:
    text = " ".join(str(item.get("text") or "").split())[:MESSAGE_CHARS]
    return f"[{item.get('date') or item.get('at') or ''}] {text}"


def prompt(candidate: SourceCandidate, at: datetime) -> str:
    read = candidate.read_data or {}
    messages = read.get("messages") or []
    return JUDGE_TEMPLATE.format(
        city=candidate.city or "unknown",
        now=at.strftime("%Y-%m-%d %H:%M UTC"),
        readable="true" if read.get("readable", True) else "false",
        title=(candidate.title or read.get("title") or "")[:200],
        about=(candidate.about or read.get("about") or "")[:1500],
        pinned=" | ".join(str(p)[:500] for p in (read.get("pinned") or [])[:3]),
        members=candidate.members or read.get("members") or 0,
        rights=json.dumps(read.get("rights") or {}, ensure_ascii=False)[:300],
        count=len(messages),
        messages="\n".join(_line(m) for m in messages[:200]),
    )


def _used(result) -> int:
    usage = (result.raw or {}).get("usage") or {}
    return int(usage.get("total_tokens") or (int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)))


def ask(candidate: SourceCandidate, row: OutreachSettings, at: datetime) -> dict:
    """The model's verdict. Raises JudgeError when the endpoint fails (the caller pauses the scout) and ValueError when the answer cannot be parsed."""
    text = prompt(candidate, at)
    result = openrouter.complete(text, system=JUDGE_SYSTEM, model=row.scout_judge_model or "chamedoon-agent", temperature=0, max_tokens=MAX_TOKENS, timeout=TIMEOUT)
    spent = _used(result) or (len(text) + len(JUDGE_SYSTEM)) // 3  # a rough count when the endpoint reports none, so the daily cap still bites
    caps.bump("tokens", spent, at=at)
    SourceCandidate.objects.filter(pk=candidate.pk).update(judge_tokens=candidate.judge_tokens + spent)
    if not result.ok or not result.text:
        raise JudgeError((result.error or "empty answer")[:200])
    return parse(result.text)


def judge(candidate: SourceCandidate, row: OutreachSettings, at: datetime | None = None) -> str:
    """Judge one candidate that has been read. Returns "passed", "failed", "parse_failed" or "paused" (endpoint down)."""
    at = at or timezone.now()
    candidate.state = CandidateState.JUDGING
    candidate.save(update_fields=["state", "updated_at"])
    try:
        verdict = ask(candidate, row, at)
    except JudgeError as exc:
        candidate.state = CandidateState.FOUND  # stays read and waiting; nothing is lost
        candidate.save(update_fields=["state", "updated_at"])
        caps.pause(row, f"judge endpoint: {exc}", at=at)
        return "paused"
    except ValueError as exc:
        candidate.state = CandidateState.FAILED
        candidate.reason = f"judge answer unreadable: {exc}"[:300]
        candidate.save(update_fields=["state", "reason", "updated_at"])
        caps.log(candidate, "parse_failed", candidate.reason, from_state=CandidateState.JUDGING, to_state=CandidateState.FAILED)
        caps.bump("judged", at=at)
        return "parse_failed"
    candidate.judge = verdict
    candidate.save(update_fields=["judge", "updated_at"])
    caps.bump("judged", at=at)
    private_preview = bool((candidate.read_data or {}).get("preview_only"))
    if verdict["pass"] and not candidate.city:
        verdict["pass"] = False
        verdict["reason"] = "city unknown: " + verdict["reason"]
    if verdict["pass"]:
        if private_preview and not (candidate.read_data or {}).get("joined"):
            data = dict(candidate.read_data or {})
            data["need_join"] = True
            candidate.read_data = data
            candidate.save(update_fields=["read_data"])
            caps.move(candidate, CandidateState.PASSED, "preview fits: " + verdict["reason"], kind="judged")
        else:
            caps.move(candidate, CandidateState.PASSED, verdict["reason"], kind="judged")
        caps.bump("passed", at=at)
        return "passed"
    caps.move(candidate, CandidateState.FAILED, verdict["reason"], kind="judged")
    return "failed"


def pending(row: OutreachSettings, limit: int = 20):
    """Read candidates waiting for a verdict, oldest first, as many as the daily token cap allows."""
    if caps.tokens_left(row) <= 0:
        return []
    found = SourceCandidate.objects.filter(state=CandidateState.FOUND, forced_off=False).exclude(read_data={}).order_by("created_at")
    out = []
    for candidate in found[: limit * 5]:  # the key tests run here: a SQL exclude on a missing JSON key drops the row too
        data = candidate.read_data or {}
        if not data:  # never read yet (NULL or {}): the planner reads it first
            continue
        if data.get("need_join") or data.get("awaiting_read"):
            continue
        out.append(candidate)
        if len(out) >= limit:
            break
    return out
