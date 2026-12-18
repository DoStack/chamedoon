"""The agent model writes the answer to a question (design OPUS-ANSWERS-2026-12-17, approved by Mohammad).

Replies v2 still decides everything that happens (remove, add media, fix a field, set an alert) and writes a draft text
from fixed templates. When the person asked a question and the switch `opus_answers` is on, the model rewrites that text
from the fact sheet (`facts.py`), their listing, the last turns and the draft. The answer is JSON `{"reply", "covered"}`
and goes out only if every check below passes; otherwise, and when the model is down, v2's text goes unchanged.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from outreach import agent, conf, facts, guard

logger = logging.getLogger(__name__)

# Actions whose text is a fixed courtesy, a removal, or a bare link: never rewritten.
SKIP_ACTIONS = {"stop", "remove", "rented", "voice", "bare_link", "none", "thanks", "cant_see", "correction"}
HISTORY_TURNS = 8
MAX_LINES = 4
MAX_TOKENS = 700

TOKEN = re.compile(r"\{link(\d+)\}")
ANY_BRACE = re.compile(r"[{}]")
HANDLE = re.compile(r"[@＠]\s*([A-Za-z0-9_]+)")
NUMBER = re.compile(r"\d+")
RAW_URL = re.compile(r"https?://|t\.me/|telegram\.me/", re.IGNORECASE)
DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


@dataclass
class Written:
    text: str
    covered: bool


def applies(chat, action: str) -> bool:
    return conf.v2("opus_answers") and action not in SKIP_ACTIONS and agent.asks(chat.burst)


def _links(chat, draft: str) -> dict[str, tuple[str, str]]:
    """token -> (what it is, URL). Their own ad (posters) or their feed (seekers), the bot start link, and every link the
    draft holds. None at all when the chat asked for no links."""
    from outreach import v2

    if chat.no_links():
        return {}
    found: list[tuple[str, str]] = []
    try:
        if chat.seeker:
            budget = v2.known_budget(chat)
            found.append(("the ads that fit them in the Mini App", agent._feed_link(chat.conversation, band=(0, int(budget)) if budget else None)))
        elif chat.own is not None:
            found.append(("their own ad in the Mini App", v2.ad_link(chat)))
        found.append(("the bot start link (new matching ads arrive in Telegram)", agent._bot_link(chat.conversation)))
    except Exception:  # a link we cannot build is a link we do not offer
        logger.exception("outreach_answers_links")
    for url in guard.URL.findall(draft):
        found.append(("a link from the draft", url))
    links: dict[str, tuple[str, str]] = {}
    for what, url in found:
        if url and url not in {item[1] for item in links.values()}:
            links[f"link{len(links) + 1}"] = (what, url)
    return links


def _stats(chat) -> str:
    """Their own ad's views, from the same source `stats_answer` uses; a count under 3 is never stated."""
    from home.stats import counts

    from outreach import templates, v2

    if chat.seeker or chat.own is None or not v2.STATS.search(chat.burst):
        return ""
    numbers = counts(chat.own, outside=True, exclude=(chat.conversation.telegram_user_id,))
    views, contacts = numbers["views"], numbers["contacts"]
    lines = [f"views of their own ad: {views}" if views >= templates.MIN_COUNT else "views of their own ad: fewer than 3, give no number"]
    lines.append(f"people who took their contact: {contacts}" if contacts >= templates.MIN_COUNT else "people who took their contact: fewer than 3, give no number")
    return "<stats>\n" + "\n".join(lines) + "\n</stats>\n"


def _listing_facts(chat) -> str:
    from outreach import guide

    listing = chat.wanted if chat.seeker else chat.own
    listing = listing or (chat.first.listing if chat.first is not None and chat.first.listing_id else None)
    return guide.facts(listing) if listing is not None else "none"


def build(chat, draft: str) -> tuple[str, dict[str, tuple[str, str]]]:
    """The prompt for the model and the link tokens it may use."""
    links = _links(chat, draft)
    for token, (_, url) in links.items():
        draft = draft.replace(url, "{" + token + "}")
    earlier = chat.conversation.turns.exclude(text="")
    if chat.turn is not None:
        earlier = earlier.filter(pk__lte=chat.turn.pk) | earlier.filter(direction="out", created_at__lte=chat.turn.created_at)
    history = list(earlier.order_by("-created_at", "-pk")[:HISTORY_TURNS])[::-1]
    lines = "\n".join(f"{'them' if item.direction == 'in' else 'us'}: {(item.text or '')[:400]}" for item in history)
    first = (chat.first.text or "")[:600] if chat.first is not None else ""
    shown = "\n".join(f"{{{token}}}: {what}" for token, (what, _) in links.items()) or "none (do not mention a link)"
    prompt = (
        f"{facts.FACTS}\n<role>{'seeker' if chat.seeker else 'poster'}</role>\n<listing>\n{_listing_facts(chat)}\n</listing>\n{_stats(chat)}"
        f"<first_message>\n{first}\n</first_message>\n<history>\n{lines}\n</history>\n<now>\n{(chat.burst or '')[:800]}\n</now>\n<draft>\n{draft}\n</draft>\n<links>\n{shown}\n</links>\n"
        "Write our reply to what they say in <now>; the history is only background."
    )
    return prompt, links


def parse(raw: str) -> dict | None:
    body = (raw or "").strip()
    body = re.sub(r"^```(?:json)?\s*|\s*```$", "", body).strip()
    try:
        data = json.loads(body)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _numbers(text: str) -> set[str]:
    return set(NUMBER.findall((text or "").translate(DIGITS)))


def verify(reply: str, covered, prompt: str, links: dict[str, tuple[str, str]]) -> str | None:
    """The reply with the real links in, or None when any check fails."""
    if not isinstance(reply, str) or not reply.strip() or not isinstance(covered, bool):
        return None
    if RAW_URL.search(reply):
        return None
    used = TOKEN.findall(reply)
    if any(f"link{number}" not in links for number in used) or ANY_BRACE.search(TOKEN.sub("", reply)):
        return None
    allowed = {name.lower() for name in HANDLE.findall(facts.FACTS)}
    from home import conf as home_conf

    allowed.add(home_conf.bot_username().lower())
    if any(name.lower() not in allowed for name in HANDLE.findall(reply)):
        return None
    if _numbers(TOKEN.sub("", reply)) - _numbers(prompt):
        return None
    if len([line for line in reply.split("\n") if line.strip()]) > MAX_LINES:
        return None
    text = re.sub(r"\}[،.؛:!؟]+", "}", reply)
    text = re.sub(r"(?<=\S)(\{link\d+\})", r" \1", text)
    text = re.sub(r"(\{link\d+\})(?=\S)", r"\1 ", text)
    return TOKEN.sub(lambda match: links[f"link{match.group(1)}"][1], text).strip()


def rewrite(chat, draft: str, action: str) -> Written | None:
    """The model's checked answer for this question, or None: v2's draft then goes out as it is."""
    if not applies(chat, action):
        return None
    try:
        from outreach.model import ask

        prompt, links = build(chat, draft)
        result = ask(prompt, system=facts.SYSTEM, temperature=0.3, max_tokens=MAX_TOKENS, fallback=False)
        if not result.ok:
            logger.warning("outreach_answers_model_failed error=%s", (result.error or "")[:200])
            return None
        data = parse(result.text)
        if data is None:
            logger.warning("outreach_answers_bad_json")
            return None
        text = verify(data.get("reply"), data.get("covered"), prompt, links)
        if text is None:
            logger.warning("outreach_answers_check_failed reply=%s", str(data.get("reply"))[:300])
            return None
        try:
            text = guard.check(text, earlier=agent._sent_texts(chat.conversation))
        except guard.Blocked as exc:
            logger.warning("outreach_answers_guard reason=%s", exc.reason)
            return None
        return Written(text=text, covered=data["covered"])
    except Exception:  # the answer is an extra: any failure leaves v2's text as it was
        logger.exception("outreach_answers_error")
        return None
