"""The judge: reads one group (read only, before any join) and says whether it is worth joining.

Inputs: title, about, pinned message, rules, members, the last messages and the default rights. The model answers one
JSON object; the numbers that code can know better than the model (alive, can_post from rights, total score) are
decided here, so the model cannot talk the gate open. Gates (Mohammad 2026-12-18): city-Iranian score >= 70, not a
competitor, alive (a post in the last 14 days), and we may write there (open or reply_only).

A competitor is a group whose main content is housing listings or courier/traveler matching, or one run by a competing
service. A mixed نیازمندی group (housing among many other things) is allowed.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta

from outreach.groupagent import limits, rules
from outreach.models import OutreachGroup

logger = logging.getLogger("chamedoon.outreach")

MIN_IRANIAN = 70
ALIVE_DAYS = 14
RECHECK_ACTIVE = timedelta(days=30)
RECHECK_DROPPED = timedelta(days=60)
MAX_MESSAGES = 200
MAX_CHARS = 14000
CAN_POST = ("open", "reply_only", "closed")
TOPICS = ("city-chat", "students", "newcomers", "jobs", "buy-sell", "families", "business", "news", "hobby")
REPLY_ONLY_TOPICS = ("jobs", "business", "hobby")  # no shares there, only answers to real questions

SYSTEM = (
    "You judge one public Telegram group for Chamedoon, a free Persian housing and courier service for Iranians abroad. "
    "You read only the text you are given and answer with one JSON object, nothing else."
)


def prompt(group: OutreachGroup, data: dict) -> str:
    lines, used = [], 0
    for line in (data.get("sample") or [])[:MAX_MESSAGES]:
        line = " ".join(str(line).split())[:140]
        if used + len(line) > MAX_CHARS:
            break
        lines.append(f"- {line}")
        used += len(line)
    talk = "\n".join(lines) or "(no messages readable)"
    rights = "members may send messages" if data.get("can_send", True) else "members may NOT send messages (read-only group)"
    return f"""<group>
title: {group.title}
city we want: {group.city}
members: {group.members}
about, pinned message and rules:
{(data.get("rules_text") or group.about or "(none)")[:2500]}
default rights: {rights}
last post: {data.get("last_msg_days", "unknown")} days ago
last messages, newest first:
{talk}
</group>

<task>
Judge this group from the text above only. If the text does not show something, say so in the reason; never guess.
The rules below apply to every group, with no exceptions.
- iranian: 0 to 100. How sure you are that this is a group of Persian speakers living in or moving to {group.city or "our city"} (people talk about life there, its streets, universities, offices, prices). 100 = clearly that city. A group for another city, a whole country, or Iran itself is below 40.
- can_post: "open" if members can write and the rules do not forbid ads or links. "reply_only" if writing is allowed but ads, links or promotion are forbidden or only answers to questions fit. "closed" if members cannot write or the rules ban every outside message.
- competitor: "yes" if the main content is housing listings (rent, sublet, rooms) or courier and traveler matching, or if the group is run by a competing housing or courier service. "no" for mixed classified (نیازمندی) groups and everything else.
- topic: exactly one of city-chat, students, newcomers, jobs, buy-sell, families, business, news, hobby.
- reason: one short plain Persian sentence a person can read, saying why you scored it so.
</task>

<output_format>
{{"iranian": 0-100, "can_post": "open|reply_only|closed", "competitor": "yes|no", "topic": "...", "reason": "..."}}
</output_format>"""


def parse(text: str) -> dict | None:
    found = re.search(r"\{.*\}", text or "", re.S)
    if not found:
        return None
    try:
        data = json.loads(found.group(0))
        score = int(float(data.get("iranian")))
    except (ValueError, TypeError):
        return None
    can_post, competitor, topic = str(data.get("can_post", "")).strip(), str(data.get("competitor", "")).strip().lower(), str(data.get("topic", "")).strip()
    if can_post not in CAN_POST or competitor not in {"yes", "no"} or topic not in TOPICS:
        return None
    return {"iranian": max(0, min(100, score)), "can_post": can_post, "competitor": competitor == "yes", "topic": topic, "reason": str(data.get("reason", ""))[:280]}


def ask_model(group: OutreachGroup, data: dict) -> dict | None:
    """The model's judgement, or None when the model is down: then the group waits, it is never joined unread."""
    from outreach.model import ask

    try:
        result = ask(prompt(group, data), system=SYSTEM, temperature=0.1, max_tokens=400, usable=lambda text: parse(text) is not None)
    except Exception:
        logger.exception("group judge failed")
        return None
    return parse(getattr(result, "text", "") or "")


def judge(group: OutreachGroup, data: dict, *, msgs_24h: int | None, now: datetime | None = None) -> dict | None:
    """Judge one read group. Writes the judge fields on the group and returns them; None when the model could not answer."""
    now = now or limits.now()
    got = ask_model(group, data)
    if got is None:
        return None
    days = data.get("last_msg_days")
    alive = bool(isinstance(days, (int, float)) and days <= ALIVE_DAYS) if days is not None else bool(msgs_24h)
    can_post = "closed" if data.get("can_send") is False else got["can_post"]
    sample = [str(item) for item in (data.get("sample") or [])][:40]
    parts = rules.score_parts(group, msgs_24h=msgs_24h, sample=sample)
    rules_score = min(100, sum(parts.values()))
    total = round(0.5 * got["iranian"] + 0.5 * rules_score)
    group.iranian_score, group.can_post, group.competitor = got["iranian"], can_post, got["competitor"]
    group.alive, group.topic, group.judge_reason = alive, got["topic"], got["reason"]
    group.score, group.judged_at = total, now
    group.save(update_fields=["iranian_score", "can_post", "competitor", "alive", "topic", "judge_reason", "score", "judged_at"])
    return {**got, "can_post": can_post, "alive": alive, "score": total, "rules_score": rules_score, "parts": parts}


def record_of(result: dict, why: str) -> dict:
    """What a judged decision keeps: score, its parts and the gate result, as they were at that moment (shown in the console)."""
    return {
        "score": result["score"], "iranian": result["iranian"], "rules_score": result.get("rules_score"), "parts": result.get("parts") or {},
        "can_post": result["can_post"], "competitor": result["competitor"], "alive": result["alive"], "topic": result["topic"],
        "min_iranian": MIN_IRANIAN, "min_score": limits.MIN_SCORE_TO_JOIN, "gate": "pass" if not why else "fail",
    }


def gate(result: dict) -> str:
    """Why the group fails the gate, in Persian for the console, or "" when it may be joined."""
    if result["competitor"]:
        return "رقیب است: بیشتر آگهی خانه یا بار و مسافر است. " + result["reason"]
    if result["iranian"] < MIN_IRANIAN:
        return f"ایرانیِ این شهر بودنش {result['iranian']} از ۱۰۰ است (حداقل {MIN_IRANIAN}). " + result["reason"]
    if not result["alive"]:
        return "گروه مرده است: در ۱۴ روز اخیر پیامی نیامده."
    if result["can_post"] == "closed":
        return "نمی‌شود در آن نوشت. " + result["reason"]
    if result["score"] < limits.MIN_SCORE_TO_JOIN:
        return f"امتیاز کل {result['score']} از ۱۰۰ کمتر از {limits.MIN_SCORE_TO_JOIN} است. " + result["reason"]
    return ""


def schedule_recheck(group: OutreachGroup, *, dropped: bool, now: datetime | None = None) -> None:
    """Dropped groups are judged again after 60 days, groups we work in after 30."""
    now = now or limits.now()
    group.recheck_at = now + (RECHECK_DROPPED if dropped else RECHECK_ACTIVE)
    group.save(update_fields=["recheck_at"])
