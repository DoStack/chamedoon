"""What the worker reports back for the three scout task kinds."""

from __future__ import annotations

import json
from datetime import datetime

from outreach.groupagent import results as group_results
from outreach.models import CandidateState, GroupActionKind, OutreachGroupAction, OutreachSettings, SourceCandidate
from outreach.scout import caps, cities, find
from outreach.scout.planner import MAX_READ_FAILS

MAX_ITEMS = 200


def _candidate(action: OutreachGroupAction) -> SourceCandidate | None:
    try:
        pk = json.loads(action.text or "{}").get("candidate")
    except ValueError:
        return None
    return SourceCandidate.objects.filter(pk=pk).first() if pk else None


def search_done(action: OutreachGroupAction, group, ok: bool, data: dict, error: str, now: datetime) -> str:
    if not ok:
        group_results._done(action, now, ok=False, error=error or "search_failed")
        caps.log(None, "search_failed", f"{action.account.name}: {error or 'error'}"[:300], actor="scout")
        return "failed"
    new = 0
    for item in (data.get("found") or [])[:MAX_ITEMS]:
        if not isinstance(item, dict):
            continue
        city = cities.canon(str(item.get("city") or ""))
        if find.add(
            found_by="search",
            detail=str(item.get("query") or item.get("via") or "search")[:200],
            username=str(item.get("username") or "").lstrip("@"),
            tg_id=item.get("tg_id") if isinstance(item.get("tg_id"), int) else None,
            title=str(item.get("title") or "")[:200],
            about=str(item.get("about") or "")[:1000],
            city=city,
            members=item.get("members") if isinstance(item.get("members"), int) else 0,
            at=now,
        ):
            new += 1
    for name in (data.get("links") or [])[:MAX_ITEMS]:
        if find.add(found_by="snowball", detail=f"seen in {action.account.name} chats", username=str(name), at=now):
            new += 1
    group_results._done(action, now)
    caps.log(None, "search", f"{action.account.name}: {new} new candidates", actor="scout")
    return f"found_{new}"


def read_done(action: OutreachGroupAction, group, ok: bool, data: dict, error: str, now: datetime) -> str:
    candidate = _candidate(action)
    if candidate is None:
        group_results._done(action, now, ok=False, error="no_candidate")
        return "ignored"
    if not ok:
        group_results._done(action, now, ok=False, error=error or "read_failed")
        caps.log(candidate, "read_failed", error or "error", actor="scout")
        fails = candidate.events.filter(kind="read_failed").count()
        if error in {"not_found", "banned", "invalid_invite"} or fails >= MAX_READ_FAILS:
            caps.move(candidate, CandidateState.SKIPPED, f"cannot read ({error or 'error'})", kind="read_gave_up", at=now)
        return "failed"
    read = data.get("read") if isinstance(data.get("read"), dict) else {}
    read["preview_only"] = bool(read.get("preview_only"))
    if (candidate.read_data or {}).get("joined"):
        read["joined"] = True
        read["preview_only"] = False
    changed = []
    for field, key, cap in (("title", "title", 200), ("about", "about", 1000)):
        if read.get(key):
            setattr(candidate, field, str(read[key])[:cap])
            changed.append(field)
    if isinstance(read.get("members"), int):
        candidate.members = read["members"]
        changed.append("members")
    if isinstance(read.get("tg_id"), int):
        candidate.tg_id = read["tg_id"]
        changed.append("tg_id")
    candidate.read_data = read
    candidate.save(update_fields=[*changed, "read_data", "updated_at"])
    find.snowball(read, candidate, now)
    group_results._done(action, now)
    return "read"


def join_done(action: OutreachGroupAction, group, ok: bool, data: dict, error: str, now: datetime) -> str:
    candidate = _candidate(action)
    if candidate is None:
        group_results._done(action, now, ok=False, error="no_candidate")
        return "ignored"
    if not ok:
        group_results._done(action, now, ok=False, error=error or "join_failed")
        caps.move(candidate, CandidateState.FAILED, f"cannot join ({error or 'error'})", kind="join_failed", at=now)
        return "failed"
    if isinstance(data.get("tg_id"), int):
        candidate.tg_id = data["tg_id"]
    candidate.read_data = {"joined": True, "awaiting_read": True}
    candidate.state = CandidateState.FOUND
    candidate.save(update_fields=["tg_id", "read_data", "state", "updated_at"])
    caps.log(candidate, "joined", f"joined by {action.account.name}", from_state=CandidateState.PASSED, to_state=CandidateState.FOUND, actor="scout")
    caps.bump("joins", at=now)
    group_results._done(action, now)
    return "joined"


HANDLERS = {
    GroupActionKind.SCOUT_SEARCH: search_done,
    GroupActionKind.SCOUT_READ: read_done,
    GroupActionKind.SCOUT_JOIN: join_done,
}
