"""Reading a group: which groups to skip and why, how good a group looks, and what its rules allow.

The keyword check runs first and is certain. The agent model reads what the keywords cannot judge (does the pinned
message forbid ads, is it a city community). If the model is down the group waits for tomorrow; it is never joined unread.
"""

from __future__ import annotations

import json
import logging
import math
import re

from outreach.models import OutreachGroup

logger = logging.getLogger("chamedoon.outreach")

CITY_FA = {
    "toronto": "تورنتو",
    "montreal": "مونترال",
    "vancouver": "ونکوور",
    "berlin": "برلین",
    "hamburg": "هامبورگ",
    "cologne": "کلن",
}
SEARCH_WORDS_FA = ("ایرانیان", "فارسی زبانان", "ایرانی ها", "مهاجران")
HOUSING = re.compile(r"(اجاره|سابلت|رهن|اتاق|مسکن|آپارتمان|sublet|rent\b|housing|apartment|\bwg\b|wohnung)", re.I)
COURIER = re.compile(r"(باربری|حمل بار|ارسال بسته|پیک\b|همسفر|مسافر.{0,10}بار|courier|parcel|shipping)", re.I)
FORCED = re.compile(r"(اد\s*کن|ادد|اجباری.{0,25}(دعوت|اد\b)|دعوت.{0,15}اجباری|add\s*\d+\s*(member|people)|invite\s*\d+)", re.I)
NO_ADS = re.compile(r"(تبلیغ(ات)?\s*(ممنوع|نکنید|نذارید|نزنید)|ممنوعیت تبلیغ|بدون تبلیغ|no\s*(ads|advert\w*|promo\w*|spam)|advertis\w*\s*(is\s*)?(not allowed|forbidden|banned))", re.I)
PERSIAN = re.compile(r"[\u0600-\u06FF]")


def city_names(city: str) -> list[str]:
    key = (city or "").strip().lower()
    return [value for value in (key, CITY_FA.get(key, "")) if value]


def search_queries(city: str) -> list[str]:
    fa = CITY_FA.get((city or "").strip().lower(), "")
    out = [f"Iranians {city}", f"Persian {city}"]
    if fa:
        out += [f"{word} {fa}" for word in SEARCH_WORDS_FA] + [fa]
    return out[:6]


def prefilter(title: str, about: str, *, members: int, msgs_24h: int | None, megagroup: bool = True) -> str:
    """The reason to skip a group, in words, or "" when no keyword rule says skip."""
    head = f"{title}\n{about}"
    if not megagroup:
        return "کانال است، نه گروه؛ نمی‌شود در آن نوشت."
    if HOUSING.search(title):
        return "گروه خانه و اجاره است؛ در گروه خانه تبلیغ نمی‌کنیم."
    if COURIER.search(title):
        return "گروه بار و مسافر است؛ در گروه بار تبلیغ نمی‌کنیم."
    if len(HOUSING.findall(about)) >= 3:
        return "توضیح گروه بیشتر درباره خانه و اجاره است."
    if len(COURIER.findall(about)) >= 2:
        return "توضیح گروه بیشتر درباره بار و مسافر است."
    if FORCED.search(head):
        return "عضو‌گیری اجباری دارد (اد کردن)."
    if NO_ADS.search(head):
        return "قانون گروه تبلیغ را ممنوع کرده."
    if msgs_24h is not None and msgs_24h < 3:
        return "گروه مرده است: کمتر از ۳ پیام در ۲۴ ساعت."
    if members and members < 100:
        return "کمتر از ۱۰۰ عضو دارد."
    return ""


def score(group: OutreachGroup, *, msgs_24h: int | None, sample: list[str]) -> int:
    """0 to 100: size, activity, Persian talk, our city named."""
    members = max(int(group.members or 0), 0)
    size = min(40, max(0, int(14 * math.log10(max(members, 1)) - 14))) if members else 0
    active = 0 if not msgs_24h else 25 if msgs_24h >= 50 else 18 if msgs_24h >= 15 else 10 if msgs_24h >= 5 else 4
    text = " ".join(sample or [])
    letters = [ch for ch in text if ch.isalpha()]
    persian = 15 if letters and len(PERSIAN.findall(text)) / len(letters) >= 0.7 else 0
    where = f"{group.title} {group.about}".lower()
    city = 20 if any(name.lower() in where for name in city_names(group.city)) else 0
    return min(100, size + active + persian + city)


SYSTEM = (
    "You read the public description, pinned message and rules of one Telegram group for a Persian housing service "
    "called Chamedoon. You decide whether the group is a general community group where a short, honest message from "
    "the Chamedoon team may be posted. You answer only with one JSON object."
)


def verdict_prompt(group: OutreachGroup, rules_text: str, sample: list[str]) -> str:
    talk = "\n".join(f"- {line[:160]}" for line in (sample or [])[:12]) or "(not readable)"
    return f"""<group>
title: {group.title}
city we care about: {group.city}
members: {group.members}
description, pinned message and rules:
{rules_text[:2500] or "(none)"}
recent messages:
{talk}
</group>

<task>
Decide from the text above only. Do not guess what is not written.
kind: one of general, housing, courier, forced_invite, off_topic, dead, ads_banned, other.
  general = a community group of Persian speakers of this city or country (talk, questions, newcomers, events).
  housing = mostly rent and sublet posts. courier = mostly parcels and travellers. forced_invite = members must add others.
  off_topic = another city, jobs only, crypto, adult, gambling, trading or spam. ads_banned = the rules forbid ads or promotion.
posting_ok: "yes" only when the rules do not forbid ads, links or promotion. "no" when they do. "unclear" when the text does not say.
reason: one short plain Persian sentence a person can read, saying why.
</task>

<output_format>
{{"kind": "...", "posting_ok": "yes|no|unclear", "reason": "..."}}
</output_format>"""


def read_verdict(group: OutreachGroup, rules_text: str, sample: list[str]) -> dict | None:
    """The model's verdict as a dict, or None when the model is down or answers something else."""
    from outreach.model import ask

    def usable(text: str) -> bool:
        return parse_verdict(text) is not None

    try:
        result = ask(verdict_prompt(group, rules_text, sample), system=SYSTEM, temperature=0.1, max_tokens=300, usable=usable)
    except Exception:  # the model is a service: any failure means «read it tomorrow», never «join unread»
        logger.exception("group verdict failed")
        return None
    return parse_verdict(getattr(result, "text", "") or "")


KINDS = {"general", "housing", "courier", "forced_invite", "off_topic", "dead", "ads_banned", "other"}


def parse_verdict(text: str) -> dict | None:
    found = re.search(r"\{.*\}", text or "", re.S)
    if not found:
        return None
    try:
        data = json.loads(found.group(0))
    except ValueError:
        return None
    kind, ok = str(data.get("kind", "")).strip(), str(data.get("posting_ok", "")).strip()
    if kind not in KINDS or ok not in {"yes", "no", "unclear"}:
        return None
    return {"kind": kind, "posting_ok": ok, "reason": str(data.get("reason", ""))[:240]}


KIND_REASON = {
    "housing": "گروه خانه و اجاره است.",
    "courier": "گروه بار و مسافر است.",
    "forced_invite": "عضو‌گیری اجباری دارد.",
    "off_topic": "موضوع گروه به کار ما نمی‌خورد.",
    "dead": "گروه مرده است.",
    "ads_banned": "قانون گروه تبلیغ را ممنوع کرده.",
    "other": "گروه عمومی شهر نیست.",
}


def verdict_skip(verdict: dict) -> str:
    """The skip reason of a model verdict, or "" when the group may be joined."""
    if verdict["kind"] != "general":
        return (verdict["reason"] or KIND_REASON.get(verdict["kind"], "")).strip() or KIND_REASON["other"]
    if verdict["posting_ok"] == "no":
        return verdict["reason"] or KIND_REASON["ads_banned"]
    return ""
