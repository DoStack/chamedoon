"""The text of one group message, written for this group. It is always the Chamedoon team speaking, in plain spoken Persian.

A reply answers a real question first. A share offers one real home. Both say who we are and carry one link: the link
is added here, never by the model, so the model cannot change it. Nothing is invented: every number in the text must be in
what the model was given. If the model is down or breaks a rule the group simply waits; there is no template to fall back on,
because the same sentence in many groups is what gets posts deleted.
"""

from __future__ import annotations

import logging
import re

from outreach.models import OutreachGroup

logger = logging.getLogger("chamedoon.outreach")

SYSTEM = (
    "You write one short Telegram message in simple spoken Persian for the Chamedoon team (چمدونِ خانه), a free Persian "
    "housing feed. You never pretend to be a happy user. You never invent a fact, a price or an address."
)
DIGITS = re.compile(r"[0-9\u06F0-\u06F9\u0660-\u0669]+")
TRANS = str.maketrans("\u06F0\u06F1\u06F2\u06F3\u06F4\u06F5\u06F6\u06F7\u06F8\u06F9\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669", "01234567890123456789")
MAX_LEN = 420
BANNED = ("تضمینی", "فوری بگیرید", "فرصت محدود", "حتما بخرید", "!!")


REPLY_ONLY_TOPICS = {"jobs", "business"}
# What a share is about, by the topic of the group (CONTENT-SPEC 2.6). Only what the material holds may be said.
TOPIC_ANGLE = {
    "students": "Say it for students: pick the cheapest room or shared home in the material, near a campus only if the text says so.",
    "newcomers": "Say it for people who just arrived: this is a first-rental home, and the free feed means they need not scan 20 groups.",
    "families": "Say it for families: use a home with 2 or 3 bedrooms and its budget, only if the material is one.",
    "buy-sell": "This group trades things. Say that چمدونِ باربری matches people who need to send something with travelers on the way. No prices, no promises.",
    "city-chat": "Say it as one real home of the day, or a market number from the material.",
    "news": "Say it as one real home of the day, or a market number from the material.",
}


def prompt(group: OutreachGroup, *, mode: str, source: str, variant: int) -> str:
    rules = (group.conditions or group.about or "")[:1200]
    if mode == "reply":
        job = (
            "Someone in the group asked the question below. Answer it for real in 1 to 3 short sentences with what you can say "
            "honestly. Then, only if it fits the question, add one short sentence that Chamedoon has a free feed of homes in "
            f"{group.city} and the link follows."
        )
        material = f"<question>\n{source[:600]}\n</question>"
    else:
        job = (
            "Share the home below with the group in 2 to 3 short sentences. The first words say the message is from the "
            "Chamedoon team. Say what the home is and what it costs, using only the numbers in the text. The link follows."
        )
        material = f"<home>\n{source[:900]}\n</home>"
    angle = TOPIC_ANGLE.get(group.topic or "", "") if mode == "share" else ""
    if angle:
        job = f"{job}\n{angle}"
    shape = (
        "Write it as a short plain statement." if variant == 1 else "Write it as one friendly sentence of context and then one clear line with the offer."
    )
    return f"""<group>
title: {group.title}
city: {group.city}
what the group allows (from its own description and rules):
{rules or "(nothing written)"}
</group>

{material}

<task>
{job}
{shape}
</task>

<constraints>
- Persian, spoken and simple, 60 to 380 characters, no hashtags, no emoji chains, no slogans.
- The text MUST say it is from the Chamedoon team (تیم چمدون) once.
- Every number in your text MUST be in the material above. Do not add any other fact.
- Do not write a link. It is added after your text.
- Respect what the group allows. If its rules do not let a message like this through, write exactly: SKIP
</constraints>

<output_format>
Only the message text, or SKIP.
</output_format>"""


def valid(text: str, source: str) -> bool:
    text = (text or "").strip()
    if not (50 <= len(text) <= MAX_LEN) or "چمدون" not in text or "http" in text or "t.me" in text:
        return False
    if any(word in text for word in BANNED):
        return False
    allowed = {item.translate(TRANS) for item in DIGITS.findall(source)}
    return all(item.translate(TRANS) in allowed for item in DIGITS.findall(text))


def write(group: OutreachGroup, *, mode: str, source: str, variant: int) -> str:
    """The message body, or "" when the model is down, says SKIP or breaks a rule."""
    from outreach.model import ask

    try:
        result = ask(
            prompt(group, mode=mode, source=source, variant=variant),
            system=SYSTEM,
            temperature=0.6,
            max_tokens=500,
            usable=lambda value: value.strip() == "SKIP" or valid(value, source),
        )
    except Exception:
        logger.exception("group text failed")
        return ""
    text = (getattr(result, "text", "") or "").strip()
    return text if valid(text, source) else ""
