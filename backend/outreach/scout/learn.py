"""Steps 1 (web research) and 5 (weekly learning): which find method makes kept sources, how much of a trial source's listings we already knew, and next week's keyword matrix.

All model calls go to the judge combo only. When it fails the scout pauses; nothing falls back to another model.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

from ai import openrouter
from outreach.models import CandidateState, OutreachSettings, ScoutKeywords, SourceCandidate, SourceEvent
from outreach.scout import caps, cities, find
from outreach.scout.judge import MAX_TOKENS, TIMEOUT, _used
from outreach.scout.prompts import MATRIX_SYSTEM, MATRIX_TEMPLATE, WEB_SYSTEM

MATRIX_EVERY = timedelta(days=7)
WEB_EVERY = timedelta(hours=24)
KEPT_STATES = (CandidateState.ACTIVE, CandidateState.TRIAL)


def method_stats(since: datetime) -> dict[str, dict[str, int]]:
    """Per find method: candidates found, passed the judge, kept after the trial."""
    out = {m: {"found": 0, "passed": 0, "kept": 0} for m in find.METHODS}
    kept = set(SourceEvent.objects.filter(kind="trial_keep").values_list("candidate_id", flat=True))
    passed = set(SourceEvent.objects.filter(kind="judged", to_state=CandidateState.PASSED).values_list("candidate_id", flat=True)) | kept
    for pk, method in SourceCandidate.objects.filter(created_at__gte=since).values_list("pk", "found_by"):
        row = out.setdefault(method, {"found": 0, "passed": 0, "kept": 0})
        row["found"] += 1
        row["passed"] += pk in passed
        row["kept"] += pk in kept
    return out


def city_coverage(at: datetime | None = None, days: int = 30) -> dict[str, int | None]:
    """City -> average share of a trial source's listings that we already had from other sources."""
    at = at or caps.now()
    out: dict[str, list[int]] = {}
    for city, pct in SourceCandidate.objects.filter(coverage_pct__isnull=False, trial_started_at__gte=at - timedelta(days=days)).values_list("city", "coverage_pct"):
        out.setdefault(city, []).append(pct)
    return {city: (sum(out[city]) // len(out[city]) if out.get(city) else None) for city in cities.CITIES}


def _ask(system: str, text: str, row: OutreachSettings, at: datetime) -> dict | None:
    """One call to the judge combo. None when the endpoint failed (the scout is paused) or the answer is not a JSON object."""
    if caps.tokens_left(row, at) <= 0:
        return None
    result = openrouter.complete(text, system=system, model=row.scout_judge_model or "chamedoon-agent", temperature=0.3, max_tokens=MAX_TOKENS, timeout=TIMEOUT)
    caps.bump("tokens", _used(result) or (len(text) + len(system)) // 3, at=at)
    if not result.ok or not result.text:
        caps.pause(row, f"judge endpoint: {(result.error or 'empty answer')[:150]}", at=at)
        return None
    match = re.search(r"\{.*\}", result.text, re.S)
    try:
        data = json.loads(match.group(0)) if match else None
    except ValueError:
        data = None
    return data if isinstance(data, dict) else None


def rebuild_matrix(row: OutreachSettings, at: datetime | None = None) -> ScoutKeywords | None:
    """Weekly: ask the judge model for a new matrix, steered by what found kept sources. Stored as a new version."""
    at = at or caps.now()
    last = ScoutKeywords.objects.filter(active=True).order_by("-version").first()
    if last and at - last.created_at < MATRIX_EVERY:
        return None
    version, matrix = find.active_matrix()
    kept_ids = SourceEvent.objects.filter(kind="trial_keep").values_list("candidate_id", flat=True)
    kept = list(SourceCandidate.objects.filter(pk__in=kept_ids, found_by="search").values_list("found_detail", flat=True)[:30])
    useless = list(SourceCandidate.objects.filter(state__in=(CandidateState.FAILED, CandidateState.OFF), found_by="search").values_list("found_detail", flat=True)[:30])
    tried = sorted({q for qs in matrix.values() for q in qs})
    text = MATRIX_TEMPLATE.format(
        tried=json.dumps(tried, ensure_ascii=False), kept=json.dumps(kept, ensure_ascii=False), useless=json.dumps(useless, ensure_ascii=False),
        covered=json.dumps([c for c, pct in city_coverage(at).items() if (pct or 0) >= 90], ensure_ascii=False),
    )
    data = _ask(MATRIX_SYSTEM, text, row, at)
    if not data:
        return None
    new = find.store_matrix(data, note=f"weekly rebuild from v{version}")
    if not new.matrix:
        new.delete()
        return None
    ScoutKeywords.objects.exclude(pk=new.pk).update(active=False)
    caps.log(None, "matrix", f"keyword matrix v{new.version}: {sum(len(v) for v in new.matrix.values())} queries", actor="scout")
    return new


def web_research(row: OutreachSettings, at: datetime | None = None) -> int:
    """Daily: the judge model looks for groups on the public web, city by city. Only names it saw in a source are kept (find.add dedupes)."""
    at = at or caps.now()
    if SourceEvent.objects.filter(kind="web_research", created_at__gte=at - WEB_EVERY).exists():
        return 0
    new = 0
    for city in cities.CITIES:
        data = _ask(WEB_SYSTEM, f"City: {city} ({', '.join(cities.spellings(city))}). Today: {at:%Y-%m-%d}.", row, at)
        if caps.paused(row, at):
            break
        for item in (data or {}).get("found") or []:
            if isinstance(item, dict) and find.add(found_by="web", detail=str(item.get("source") or "web")[:200], username=str(item.get("username") or "").lstrip("@"), title=str(item.get("title") or "")[:200], city=city, at=at):
                new += 1
    caps.log(None, "web_research", f"{new} new candidates from the web", actor="scout")
    return new
