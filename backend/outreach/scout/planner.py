"""What the source scout asks the Telegram worker to do. The backend decides; the worker only talks to Telegram.

Called by the worker endpoint before the group planner: the scout readers (niloofar, sara) need not have the group job on.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Q

from outreach.groupagent import limits
from outreach.models import (
    CandidateState,
    GroupActionKind,
    GroupActionStatus,
    OutreachAccount,
    OutreachGroupAction,
    OutreachSettings,
    SourceCandidate,
)
from outreach.scout import caps, find

SEARCH_EVERY = timedelta(hours=24)
READ_RETRY = timedelta(hours=6)
MAX_READ_FAILS = 2
LIVE = (GroupActionStatus.PENDING, GroupActionStatus.CLAIMED)


def _claim(action: OutreachGroupAction, at: datetime) -> OutreachGroupAction:
    action.status = GroupActionStatus.CLAIMED
    action.claimed_at = at
    action.save(update_fields=["status", "claimed_at"])
    return action


def release_stale(at: datetime) -> int:
    return OutreachGroupAction.objects.filter(kind__in=caps.SCOUT_KINDS, status=GroupActionStatus.CLAIMED, claimed_at__lt=at - limits.CLAIM_TIMEOUT).update(
        status=GroupActionStatus.PENDING, claimed_at=None
    )


def payload(candidate: SourceCandidate) -> str:
    data = candidate.read_data or {}
    return json.dumps(
        {"candidate": candidate.pk, "username": candidate.username, "invite_hash": candidate.invite_hash, "tg_id": candidate.tg_id, "joined": bool(data.get("joined"))},
        ensure_ascii=False,
    )


def searched_lately(account: OutreachAccount, at: datetime) -> bool:
    """One search a day for each account over both lanes: the promo lane's search counts as well."""
    return OutreachGroupAction.objects.filter(
        account=account, kind__in=(GroupActionKind.SEARCH, GroupActionKind.SCOUT_SEARCH), status__in=caps.SPENT, created_at__gte=at - SEARCH_EVERY
    ).exists()


def covered_by_city() -> dict[str, int]:
    """City -> best coverage % of the sources trialled lately. A city at 90% or more needs fewer search slots."""
    out: dict[str, int] = {}
    for city, pct in SourceCandidate.objects.filter(coverage_pct__isnull=False, trial_started_at__gte=caps.now() - timedelta(days=30)).values_list("city", "coverage_pct"):
        out[city] = max(out.get(city, 0), pct)
    return out


def _unread(at: datetime):
    waiting = SourceCandidate.objects.filter(state=CandidateState.FOUND, forced_off=False).filter(Q(read_data__isnull=True) | Q(read_data={}) | Q(read_data__awaiting_read=True))
    busy = OutreachGroupAction.objects.filter(kind=GroupActionKind.SCOUT_READ, status__in=LIVE).values_list("text", flat=True)
    busy_ids = set()
    for text in busy:
        try:
            busy_ids.add(json.loads(text).get("candidate"))
        except ValueError:
            continue
    tried = at - READ_RETRY
    recent = OutreachGroupAction.objects.filter(kind=GroupActionKind.SCOUT_READ, created_at__gte=tried).values_list("text", flat=True)
    recent_ids = set()
    for text in recent:
        try:
            recent_ids.add(json.loads(text).get("candidate"))
        except ValueError:
            continue
    return [c for c in waiting.order_by("created_at")[:60] if c.pk not in busy_ids and c.pk not in recent_ids]


def _joinable(at: datetime):
    waiting = SourceCandidate.objects.filter(state=CandidateState.PASSED, forced_off=False, read_data__need_join=True).order_by("updated_at")
    busy = set()
    for text in OutreachGroupAction.objects.filter(kind=GroupActionKind.SCOUT_JOIN, status__in=LIVE).values_list("text", flat=True):
        try:
            busy.add(json.loads(text).get("candidate"))
        except ValueError:
            continue
    return [c for c in waiting[:20] if c.pk not in busy]


def next_task(account: OutreachAccount, at: datetime | None = None) -> OutreachGroupAction | None:
    """The next scout task for this account (already handed out) or None. Every cap is checked here, in this order."""
    at = at or caps.now()
    row = OutreachSettings.load()
    if caps.paused(row, at) or caps.reader_block(account, at):
        return None
    release_stale(at)
    with transaction.atomic():
        row = OutreachSettings.objects.select_for_update().get(pk=row.pk)
        if caps.paused(row, at):
            return None
        pending = OutreachGroupAction.objects.filter(account=account, kind__in=caps.SCOUT_KINDS, status=GroupActionStatus.PENDING, due_at__lte=at).order_by("due_at").first()
        if pending is not None:
            return _claim(pending, at)
        if (row.scout_search_at is None or at - row.scout_search_at >= SEARCH_EVERY) and not searched_lately(account, at):
            row.scout_search_at = at
            row.save(update_fields=["scout_search_at"])
            plan = find.search_plan(covered_by_city())
            return _claim(OutreachGroupAction.objects.create(account=account, kind=GroupActionKind.SCOUT_SEARCH, text=json.dumps(plan, ensure_ascii=False)), at)
        if caps.reads_today(account, at) < caps.READS_PER_ACCOUNT_DAY:
            for candidate in _unread(at):  # a private candidate is first read as an invite preview: no join needed
                return _claim(OutreachGroupAction.objects.create(account=account, kind=GroupActionKind.SCOUT_READ, text=payload(candidate)), at)
        if not caps.join_block(account, row, at):
            for candidate in _joinable(at):
                return _claim(OutreachGroupAction.objects.create(account=account, kind=GroupActionKind.SCOUT_JOIN, text=payload(candidate)), at)
    return None
