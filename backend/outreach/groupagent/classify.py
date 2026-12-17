"""Reading what an admin answered: yes (with conditions), no, or not clear. A plain keyword rule is never enough here."""

from __future__ import annotations

import json
import logging
import re

logger = logging.getLogger("chamedoon.outreach")

SYSTEM = "You read a group admin's answer to a request from the Chamedoon team and say whether they allow it. You answer only with one JSON object."


def prompt(answer: str, asked: str) -> str:
    return f"""<our_request>
{asked[:600]}
</our_request>

<admin_answer>
{answer[:800]}
</admin_answer>

<task>
decision: "yes" only when the admin clearly allows us to post, with or without conditions. "no" when they refuse or say we must stop. "unclear" for anything else (a question back, a greeting, silence about the request).
conditions: when yes, the admin's conditions in their own words (how often, which topic, which day). Else an empty string. Never add conditions they did not say.
</task>

<output_format>
{{"decision": "yes|no|unclear", "conditions": "..."}}
</output_format>"""


def parse(text: str) -> dict | None:
    found = re.search(r"\{.*\}", text or "", re.S)
    if not found:
        return None
    try:
        data = json.loads(found.group(0))
    except ValueError:
        return None
    decision = str(data.get("decision", "")).strip()
    if decision not in {"yes", "no", "unclear"}:
        return None
    return {"decision": decision, "conditions": str(data.get("conditions", ""))[:400] if decision == "yes" else ""}


def admin_answer(answer: str, asked: str) -> dict:
    """The admin's decision. A model that is down or unreadable gives "unclear": never a guessed yes."""
    from outreach.model import ask

    try:
        result = ask(prompt(answer, asked), system=SYSTEM, temperature=0.0, max_tokens=300, usable=lambda value: parse(value) is not None)
    except Exception:
        logger.exception("admin answer failed")
        return {"decision": "unclear", "conditions": ""}
    return parse(getattr(result, "text", "") or "") or {"decision": "unclear", "conditions": ""}
