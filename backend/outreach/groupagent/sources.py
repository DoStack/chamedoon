"""Where new groups come from (Group Scout). Every group keeps `found_by`, so the weekly learning knows which source pays.

Sources: keyword matrix (the model rebuilds it weekly per city), links / @mentions / forwards / folder links seen in
every group we read, channel recommendations of our channels and found channels (-> their discussion groups), public web
pages (tgstat, telemetr), the 2026-11-08 seed list, and the chats our own accounts already share.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path

from outreach.groupagent import limits, rules
from outreach.models import GroupActionKind, GroupActionStatus, OutreachAccount, OutreachGroup, OutreachGroupAction, OutreachSettings

logger = logging.getLogger("chamedoon.outreach")

SEED_FILE = Path(__file__).with_name("seed_groups.json")
MATRIX_EVERY = timedelta(days=7)
RECOMMEND_EVERY = timedelta(days=7)
RESEARCH_EVERY = timedelta(days=7)
USERNAME = re.compile(r"(?:t\.me/|telegram\.me/|@)([A-Za-z][A-Za-z0-9_]{4,31})\b")
ADDLIST = re.compile(r"(?:https?://)?t\.me/addlist/([A-Za-z0-9_-]{6,})")
NOT_GROUPS = {"joinchat", "addlist", "share", "proxy", "socks", "addstickers", "iv", "c", "s"}
SEED_CITY = {"toronto": "Toronto", "montreal": "Montreal", "vancouver": "Vancouver", "berlin": "Berlin", "hamburg": "Hamburg", "koln": "Cologne", "cologne": "Cologne"}
WEB_PAGES = ("https://tgstat.com/search?q={q}&type=group", "https://telemetr.io/en/catalog?search={q}")


def usernames(text: str) -> list[str]:
    seen, out = set(), []
    for name in USERNAME.findall(text or ""):
        low = name.lower()
        if low in NOT_GROUPS or low.endswith("bot") or low in seen:
            continue
        seen.add(low)
        out.append(low)
    return out


def remember(name: str, *, city: str, via: str, found_by: str, account: OutreachAccount, extra: dict | None = None) -> OutreachGroup | None:
    from outreach.groupagent.results import _remember

    return _remember({"username": name, "city": city, **(extra or {})}, via=via[:80], account=account, found_by=found_by)


def snowball(group: OutreachGroup, data: dict, account: OutreachAccount) -> int:
    """Links, @mentions, forward-from channels and folder links seen while reading one group."""
    where = f"seen in {group.username or group.title}"
    new = 0
    for key, found_by in (("links", "link"), ("mentions", "mention"), ("forwards", "forward")):
        for name in data.get(key) or []:
            if remember(str(name).lstrip("@"), city=group.city, via=f"{found_by} {where}", found_by=found_by, account=account):
                new += 1
    for slug in data.get("addlists") or []:
        slug = str(slug)[:80]
        if slug and not OutreachGroupAction.objects.filter(kind=GroupActionKind.ADDLIST, text=slug).exists():
            OutreachGroupAction.objects.create(account=account, kind=GroupActionKind.ADDLIST, text=slug, due_at=limits.now())
    return new


def import_seed(account: OutreachAccount) -> int:
    """The 2026-11-08 list, once: public usernames only. Only groups with a city we serve."""
    try:
        rows = json.loads(SEED_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    new = 0
    for row in rows:
        city = next((SEED_CITY[a] for a in row.get("areas") or [] if a in SEED_CITY), "")
        if row.get("kind") != "group" or not city:
            continue
        if remember(str(row.get("username") or ""), city=city, via="seed 2026-11-08", found_by="seed", account=account, extra={"title": row.get("title") or "", "members": row.get("members") or 0, "about": row.get("about") or ""}):
            new += 1
    return new


# ---- the keyword matrix -------------------------------------------------------------------------------------------

MATRIX_SYSTEM = "You build Telegram search keywords that find groups of Persian speakers in one city. You answer only with one JSON object."


def matrix_prompt(city: str, old: list[str]) -> str:
    return f"""<context>
Chamedoon is a free Persian housing and courier service. We look for public Telegram groups of Iranians living in {city}.
Keywords already used: {json.dumps(old, ensure_ascii=False)}
</context>

<task>
Write 20 new search keywords for {city}: neighbourhoods, universities and colleges, Finglish spellings (Persian written in Latin letters), and German or English phrases Iranians use there. Mix Persian and Latin script. Do not repeat the used ones.
</task>

<output_format>
{{"keywords": ["...", "..."]}}
</output_format>"""


def parse_matrix(text: str) -> list[str]:
    found = re.search(r"\{.*\}", text or "", re.S)
    try:
        words = json.loads(found.group(0)).get("keywords") if found else None
    except ValueError:
        return []
    return [" ".join(str(w).split())[:60] for w in (words or []) if isinstance(w, str) and 2 <= len(w.strip()) <= 60][:30]


def refresh_matrix(cities: list[str], now: datetime) -> bool:
    """Once a week the model rebuilds the keywords per city. False when it did not run (too early or the model is down)."""
    from outreach.model import ask

    row = OutreachSettings.load()
    if row.groups_keywords_at and now - row.groups_keywords_at < MATRIX_EVERY:
        return False
    matrix = dict(row.groups_keywords or {})
    ok = False
    for city in cities:
        try:
            result = ask(matrix_prompt(city, matrix.get(city, [])), system=MATRIX_SYSTEM, temperature=0.7, max_tokens=500, usable=lambda t: bool(parse_matrix(t)))
        except Exception:
            logger.exception("keyword matrix failed")
            continue
        words = parse_matrix(getattr(result, "text", "") or "")
        if words:
            matrix[city] = list(dict.fromkeys([*words, *matrix.get(city, [])]))[:120]
            ok = True
    if ok:
        row.groups_keywords, row.groups_keywords_at = matrix, now
        row.save(update_fields=["groups_keywords", "groups_keywords_at"])
    return ok


def queries(city: str, per_day: int = 8) -> list[str]:
    """The base queries plus a rotating slice of the matrix: each day another slice, so the whole matrix cycles."""
    base = rules.search_queries(city)
    words = (OutreachSettings.load().groups_keywords or {}).get(city, [])
    if not words:
        return base
    start = (limits.now().toordinal() * per_day) % len(words)
    rolled = [words[(start + i) % len(words)] for i in range(min(per_day, len(words)))]
    return list(dict.fromkeys([*base[:3], *rolled]))


# ---- recommendations and the web ------------------------------------------------------------------------------------


def recommend_channels() -> list[dict]:
    """Our channels and the channels we found, each with its city: Telegram recommends similar ones and their discussion groups."""
    from home.models import HomeChannel

    out = [{"username": c.username, "city": c.city} for c in HomeChannel.objects.filter(enabled=True).exclude(username="")]
    found = OutreachGroup.objects.filter(found_by__in=("keywords", "seed", "link"), state__in=("found", "checking", "joined", "active")).exclude(username="").exclude(city="")
    out += [{"username": g.username, "city": g.city} for g in found[:30]]
    return list({item["username"].lower(): item for item in out}.values())[:40]


def research_urls(cities: list[str]) -> list[dict]:
    from urllib.parse import quote

    urls = []
    for city in cities:
        for query in (f"Iranians {city}", f"{rules.CITY_FA.get(city.lower(), city)} ایرانیان"):
            urls += [{"url": page.format(q=quote(query)), "city": city} for page in WEB_PAGES]
    return urls[:16]


def web_names(pages: list) -> list[tuple[str, str]]:
    """(@username, city) pairs the worker found on public pages. Extraction is deterministic; the judge decides what they are."""
    out: list[tuple[str, str]] = []
    for page in pages or []:
        if isinstance(page, dict):
            out += [(name, str(page.get("city") or "")) for name in usernames(str(page.get("text") or "")[:200000])]
    return list(dict.fromkeys(out))[:200]


def due(kind: str, every: timedelta, now: datetime) -> bool:
    last = OutreachGroupAction.objects.filter(kind=kind).exclude(status=GroupActionStatus.CANCELLED).order_by("-created_at").values_list("created_at", flat=True).first()
    return last is None or now - last >= every
