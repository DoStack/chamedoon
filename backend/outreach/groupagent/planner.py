"""What the worker does next for one account: the backend plans, the worker only talks to Telegram.

Called by `/api/outreach/group/next/`. It hands out due work first (survival checks, admin answers, tasks that already
exist), then makes the next piece in this order: daily search, read a found group, join, look for a question, then the
post itself. Every limit is checked here, at the moment the work is handed out, not when it was planned.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Q

from outreach.groupagent import decide, limits, rules
from outreach.models import (
    GroupActionKind,
    GroupActionStatus,
    GroupState,
    OutreachAccount,
    OutreachGroup,
    OutreachGroupAction,
    OutreachSettings,
)

SEARCH_EVERY = timedelta(hours=24)
ADMIN_CHECK_EVERY = timedelta(hours=6)
SCAN_EVERY = timedelta(hours=12)
READ_RETRY = timedelta(hours=6)  # a group the agent could not judge yet is looked at again after this long
GATED = (GroupActionKind.JOIN, GroupActionKind.POST, GroupActionKind.REPLY, GroupActionKind.ASK_ADMIN)


def release_stale(now: datetime) -> int:
    """A task handed to a worker that never answered goes back to the queue."""
    return OutreachGroupAction.objects.filter(status=GroupActionStatus.CLAIMED, claimed_at__lt=now - limits.CLAIM_TIMEOUT).update(
        status=GroupActionStatus.PENDING, claimed_at=None
    )


def _gate(account: OutreachAccount, action: OutreachGroupAction, now: datetime) -> str:
    """The reason a task may not be handed out now, or "". Posting, joining and asking need every limit to pass."""
    if action.kind not in GATED:
        return ""
    if limits.settings_block(now) or limits.post_block(account, now):
        return "blocked"
    if action.kind == GroupActionKind.JOIN:
        return limits.join_block(account, now)
    if action.kind in limits.POSTING_KINDS:
        if action.group is None or limits.group_block(action.group, now):
            return "group"
        if limits.restart_block(now):
            return "restart"
        return limits.action_block(account, action.kind, now)
    return ""


def _claim(action: OutreachGroupAction, now: datetime) -> OutreachGroupAction:
    action.status = GroupActionStatus.CLAIMED
    action.claimed_at = now
    action.save(update_fields=["status", "claimed_at"])
    return action


def next_task(account: OutreachAccount, now: datetime | None = None) -> OutreachGroupAction | None:
    """The next task for this account, already marked as handed out, or None."""
    now = now or limits.now()
    row = OutreachSettings.load()
    if not row.groups_enabled or not limits.can_read(account):
        return None
    release_stale(now)
    decide.stale_admin_waits(now)
    due = OutreachGroupAction.objects.filter(account=account, status=GroupActionStatus.PENDING, due_at__lte=now).select_related("group", "account")
    for action in due.order_by("kind", "due_at", "id"):
        if action.kind == GroupActionKind.CHECK or not _gate(account, action, now):
            return _claim(action, now)
    return _plan(account, now)


@transaction.atomic
def _plan(account: OutreachAccount, now: datetime) -> OutreachGroupAction | None:
    row = OutreachSettings.objects.select_for_update().get(pk=OutreachSettings.load().pk)
    asking = OutreachGroup.objects.filter(state=GroupState.ASKED_ADMIN, account=account)
    for group in asking:
        last = OutreachGroupAction.objects.filter(group=group, kind=GroupActionKind.ADMIN_CHECK).order_by("-created_at").first()
        if last is None or now - last.created_at >= ADMIN_CHECK_EVERY:
            return _claim(OutreachGroupAction.objects.create(group=group, account=account, kind=GroupActionKind.ADMIN_CHECK), now)
    if row.groups_search_at is None or now - row.groups_search_at >= SEARCH_EVERY:
        row.groups_search_at = now
        row.save(update_fields=["groups_search_at"])
        return _claim(OutreachGroupAction.objects.create(account=account, kind=GroupActionKind.SEARCH, text=json.dumps(search_plan(), ensure_ascii=False)), now)
    unread = (
        OutreachGroup.objects.filter(state=GroupState.FOUND)
        .exclude(actions__kind=GroupActionKind.READ, actions__status__in=(GroupActionStatus.PENDING, GroupActionStatus.CLAIMED))
        .exclude(read_at__gte=now - READ_RETRY)
        .order_by("-created_at")
        .first()
    )
    if unread is not None:
        return _claim(OutreachGroupAction.objects.create(group=unread, account=account, kind=GroupActionKind.READ), now)
    if limits.settings_block(now) or limits.post_block(account, now):
        return None
    join = _plan_join(account, now)
    if join is not None:
        return _claim(join, now)
    scan = _plan_scan(account, now)
    return _claim(scan, now) if scan is not None else None


def search_plan() -> dict:
    """The queries of the daily search: each of our cities, in English and Persian, plus the words people use."""
    from home.models import HomeChannel

    cities = sorted({channel.city for channel in HomeChannel.objects.filter(enabled=True).exclude(city="")})
    return {"cities": [{"city": city, "queries": rules.search_queries(city)} for city in cities]}


def _plan_join(account: OutreachAccount, now: datetime) -> OutreachGroupAction | None:
    if limits.join_block(account, now):
        return None
    group = (
        OutreachGroup.objects.filter(state=GroupState.CHECKING, stopped=False, joined_at__isnull=True, score__gte=limits.MIN_SCORE_TO_JOIN)
        .filter(Q(account__isnull=True) | Q(account=account))
        .exclude(actions__kind=GroupActionKind.JOIN, actions__status__in=(GroupActionStatus.PENDING, GroupActionStatus.CLAIMED))
        .exclude(asked_admin_at__isnull=False)
        .exclude(actions__kind=GroupActionKind.JOIN, actions__status=GroupActionStatus.FAILED, actions__done_at__gte=now - READ_RETRY)
        .order_by("-score", "id")
        .first()
    )
    if group is None:
        return None
    group.account = account
    group.save(update_fields=["account"])
    return OutreachGroupAction.objects.create(group=group, account=account, kind=GroupActionKind.JOIN)


def _plan_scan(account: OutreachAccount, now: datetime) -> OutreachGroupAction | None:
    if limits.restart_block(now):  # after a stop one trial post goes first; nothing more until it survived 24 hours
        return None
    counts = limits.account_counts(account, now)
    if counts["posts"] >= limits.POSTS_PER_ACCOUNT_DAY and counts["replies"] >= limits.REPLIES_PER_ACCOUNT_DAY:
        return None
    candidates = OutreachGroup.objects.filter(account=account, stopped=False, state__in=(GroupState.JOINED, GroupState.ACTIVE, GroupState.RESTING)).order_by("last_post_at", "id")
    for group in candidates:
        if limits.group_block(group, now):
            continue
        busy = OutreachGroupAction.objects.filter(
            group=group, kind__in=(GroupActionKind.SCAN, GroupActionKind.POST, GroupActionKind.REPLY), status__in=(GroupActionStatus.PENDING, GroupActionStatus.CLAIMED)
        ).exists()
        recent = OutreachGroupAction.objects.filter(group=group, kind=GroupActionKind.SCAN, created_at__gte=now - SCAN_EVERY).exists()
        if busy or recent:
            continue
        return OutreachGroupAction.objects.create(group=group, account=account, kind=GroupActionKind.SCAN)
    return None
