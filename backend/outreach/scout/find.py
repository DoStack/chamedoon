"""Step 1, find: the keyword matrix, the daily search plan, and every way a candidate gets in (search, snowball, handoff, web, seed)."""

from __future__ import annotations

import re
from datetime import datetime

from django.db.models import Q

from home.models import HomeSource
from outreach.models import CandidateState, OutreachSettings, ScoutKeywords, SourceCandidate
from outreach.scout import caps, cities

METHODS = ("search", "snowball", "handoff", "web", "seed")
PUBLIC_NAME = re.compile(r"^[a-z][a-z0-9_]{4,31}$")
INVITE = re.compile(r"(?:t\.me/(?:\+|joinchat/)|^\+)([A-Za-z0-9_-]{10,40})")
ADDLIST = re.compile(r"t\.me/addlist/([A-Za-z0-9_-]{6,40})")
HOUSING_WORDS = {
    "Toronto": ["اجاره خانه تورنتو", "سابلت تورنتو", "اتاق تورنتو", "خانه ایرانیان تورنتو", "rent Toronto Iranian", "Toronto sublet room"],
    "Montreal": ["اجاره خانه مونترال", "سابلت مونترال", "اتاق مونترال", "خانه ایرانیان مونترال", "rent Montreal Iranian", "Montreal sublet"],
    "Vancouver": ["اجاره خانه ونکوور", "سابلت ونکوور", "اتاق ونکوور", "خانه ایرانیان ونکوور", "rent Vancouver Iranian", "Vancouver sublet"],
    "Berlin": ["اجاره خانه برلین", "خانه برلین", "اتاق برلین", "WG Berlin Iraner", "Wohnung Berlin Persisch", "Berlin Zwischenmiete"],
    "Hamburg": ["اجاره خانه هامبورگ", "خانه هامبورگ", "اتاق هامبورگ", "WG Hamburg Iraner", "Wohnung Hamburg Persisch", "Hamburg Zwischenmiete"],
    "Cologne": ["اجاره خانه کلن", "خانه کلن", "اتاق کلن", "WG Köln Iraner", "Wohnung Köln Persisch", "Köln Zwischenmiete"],
}


def default_matrix() -> dict[str, list[str]]:
    return {city: list(HOUSING_WORDS[city]) for city in cities.CITIES}


def active_matrix() -> tuple[int, dict[str, list[str]]]:
    row = ScoutKeywords.objects.filter(active=True).order_by("-version").first()
    if row and isinstance(row.matrix, dict) and row.matrix:
        return row.version, {city: [str(q) for q in qs if str(q).strip()] for city, qs in row.matrix.items() if cities.canon(city) and isinstance(qs, list)}
    return 0, default_matrix()


def store_matrix(matrix: dict, note: str = "") -> ScoutKeywords:
    """A new version of the matrix. Cities outside the six and empty lists are dropped; older versions stay as history."""
    clean = {cities.canon(city): [str(q).strip()[:80] for q in qs if str(q).strip()][:12] for city, qs in matrix.items() if cities.canon(city) and isinstance(qs, list)}
    clean = {city: qs for city, qs in clean.items() if qs}
    last = ScoutKeywords.objects.order_by("-version").first()
    return ScoutKeywords.objects.create(version=(last.version if last else 0) + 1, matrix=clean, note=note[:300])


def slots_for(city: str, covered: dict[str, int]) -> int:
    """Search slots a city gets today: 6 normally, 2 when 90% of what trial sources of that city post is already known."""
    return 2 if covered.get(city, 0) >= 90 else 6


def search_plan(covered: dict[str, int] | None = None) -> dict:
    version, matrix = active_matrix()
    covered = covered or {}
    out, total = [], 0
    for city in cities.CITIES:
        queries = matrix.get(city, [])[: slots_for(city, covered)]
        queries = queries[: max(0, caps.SEARCH_QUERIES_MAX - total)]
        total += len(queries)
        if queries:
            out.append({"city": city, "queries": queries})
    return {"cities": out, "matrix_version": version}


def known(username: str = "", invite_hash: str = "", tg_id: int | None = None) -> bool:
    """Already a candidate or already one of our sources."""
    username = username.lower().lstrip("@")
    q = Q(pk__in=[])
    if username:
        q |= Q(username=username)
    if invite_hash:
        q |= Q(invite_hash=invite_hash)
    if tg_id is not None:
        q |= Q(tg_id=tg_id)
    if SourceCandidate.objects.filter(q).exists():
        return True
    return bool(username and HomeSource.objects.filter(username__iexact=username).exists())


def add(*, found_by: str, detail: str = "", username: str = "", invite_hash: str = "", tg_id: int | None = None, title: str = "", about: str = "", city: str = "", members: int = 0, at: datetime | None = None) -> SourceCandidate | None:
    """A new candidate, or None when it is known, not a usable name, or has no address at all."""
    username = (username or "").strip().lstrip("@").lower()
    if username and not PUBLIC_NAME.match(username):
        username = ""
    if not username and not invite_hash:
        return None
    if known(username, invite_hash, tg_id):
        return None
    candidate = SourceCandidate.objects.create(
        username=username,
        invite_hash=invite_hash[:80],
        tg_id=tg_id,
        title=title[:200],
        about=about[:3000],
        city=cities.canon(city),
        members=int(members or 0),
        found_by=found_by if found_by in METHODS else "search",
        found_detail=detail[:200],
        state=CandidateState.FOUND,
    )
    caps.log(candidate, "found", f"{found_by}: {detail}"[:400], to_state=CandidateState.FOUND)
    caps.bump("found", at=at)
    return candidate


def from_text(text: str) -> tuple[list[str], list[str]]:
    """Public @usernames / t.me links, and private invite hashes, seen in a piece of text."""
    names = {n.lower() for n in re.findall(r"(?:t\.me/|@)([A-Za-z][A-Za-z0-9_]{4,31})(?![A-Za-z0-9_/])", text or "") if n.lower() not in {"joinchat", "addlist"}}
    hashes = set(INVITE.findall(text or ""))
    return sorted(names), sorted(hashes)


def snowball(read: dict, parent: SourceCandidate, at: datetime | None = None) -> int:
    """Candidates from one read: @usernames and t.me links, forwards-from, and invite links seen in the chat."""
    made = 0
    where = f"seen in {parent}"[:120]
    for name in list(read.get("links") or []) + list(read.get("forwards") or []):
        if find := add(found_by="snowball", detail=where, username=str(name), city=parent.city, at=at):
            made += 1
    for digest in read.get("invites") or []:
        if add(found_by="snowball", detail=where, invite_hash=str(digest), city=parent.city, at=at):
            made += 1
    return made


def handoff(*, username: str, title: str, about: str, members: int, city: str, reason: str, at: datetime | None = None) -> SourceCandidate | None:
    """A housing group the promo lane drops (it never posts there) goes to the source lane instead of being forgotten."""
    return add(found_by="handoff", detail=reason[:200], username=username, title=title, about=about, city=city, members=members, at=at)


def seed_from_file(lines: list[str]) -> int:
    """Candidates from a seed list (`@name city` or `name,city`), for the first run from SOURCES-CANDIDATES."""
    made = 0
    for line in lines:
        parts = re.split(r"[\s,;]+", line.strip())
        if len(parts) >= 1 and parts[0] and add(found_by="seed", detail="candidate list 2026-10-22", username=parts[0], city=parts[1] if len(parts) > 1 else ""):
            made += 1
    return made
