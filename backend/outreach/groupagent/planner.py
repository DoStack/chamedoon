"""What the worker does next for one account: the backend plans, the worker only talks to Telegram.

Called by `/api/outreach/group/next/`. It hands out due work first (survival checks, admin answers, tasks that already
exist), then makes the next piece in this order: daily search, read a found group, join, look for a question, then the
post itself. Every limit is checked here, at the moment the work is handed out, not when it was planned.
"""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Q

from outreach.groupagent import decide, joins, limits, rules, sources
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
REACT_GAP = timedelta(minutes=35)  # a person does not open a group every minute
REACT_PER_DAY = 8
REACT_PER_GROUP = timedelta(hours=20)
REACT_CHANCE = 0.3  # of the visits, one ends with a reaction to someone else's message
REACT_EMOJI = ("👍", "❤", "🔥", "👏")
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
    if action.kind == GroupActionKind.JOIN:  # joining has its own adaptive gate; the posting dates do not hold it back
        return limits.settings_block(now) or joins.join_block(account, action.group, now)
    if limits.settings_block(now) or limits.post_block(account, now):
        return "blocked"
    if action.kind in limits.POSTING_KINDS:
        answering = action.kind == GroupActionKind.REPLY and bool(action.target_user_id) and action.post_kind == "reply"
        if action.group is None or limits.group_block(action.group, now, answering=answering):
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
    if not limits.settings_block(now):  # a judged group waits for no read backlog: joins follow their own adaptive gate
        join = _plan_join(account, now)
        if join is not None:
            return _claim(join, now)
    unread = (
        OutreachGroup.objects.filter(state=GroupState.FOUND)
        .exclude(actions__kind=GroupActionKind.READ, actions__status__in=(GroupActionStatus.PENDING, GroupActionStatus.CLAIMED))
        .exclude(read_at__gte=now - READ_RETRY)
        .order_by("-created_at")
        .first()
    )
    if unread is not None:
        return _claim(OutreachGroupAction.objects.create(group=unread, account=account, kind=GroupActionKind.READ), now)
    if limits.settings_block(now):
        return None
    scout = _plan_scout(account, now)
    if scout is not None:
        return _claim(scout, now)
    if not limits.post_block(account, now):
        scan = _plan_scan(account, now)
        if scan is not None:
            return _claim(scan, now)
    filler = _plan_react(account, now)  # only when there is no real work: the visit is cover, not a job
    return _claim(filler, now) if filler is not None else None


def search_plan() -> dict:
    """The queries of the daily search: each of our cities, in English and Persian, plus the words people use."""
    from home.models import HomeChannel

    cities = sorted({channel.city for channel in HomeChannel.objects.filter(enabled=True).exclude(city="")})
    return {"cities": [{"city": city, "queries": sources.queries(city)} for city in cities]}


def _plan_scout(account: OutreachAccount, now: datetime) -> OutreachGroupAction | None:
    """Source work and housekeeping, one task at a time: seed, keywords, recommendations, web pages, leaving dead groups, rechecks."""
    if joins.work_block(account, now):
        return None
    from home.models import HomeChannel

    cities = sorted({c.city for c in HomeChannel.objects.filter(enabled=True).exclude(city="")})
    Kind = GroupActionKind
    if not OutreachGroup.objects.filter(found_by="seed").exists():
        sources.import_seed(account)
    sources.refresh_matrix(cities, now)  # weekly, no Telegram needed
    for kind, every, payload in (
        (Kind.RECOMMEND, sources.RECOMMEND_EVERY, sources.recommend_channels),
        (Kind.RESEARCH, sources.RESEARCH_EVERY, lambda: sources.research_urls(cities)),
    ):
        if sources.due(kind, every, now):
            items = payload()
            if items:
                made = OutreachGroupAction.objects.create(account=account, kind=kind, text=json.dumps(items, ensure_ascii=False))
                OutreachGroupAction.objects.filter(pk=made.pk).update(created_at=now)  # the weekly clock follows the planner's clock
                made.refresh_from_db()
                return made
    held = OutreachGroup.objects.filter(account=account, joined_at__isnull=False).exclude(state=GroupState.DROPPED).count()
    if held >= joins.LEAVE_AT:
        for group in joins.leave_candidates(account, 1):
            if not OutreachGroupAction.objects.filter(group=group, kind=Kind.LEAVE, status__in=(GroupActionStatus.PENDING, GroupActionStatus.CLAIMED)).exists():
                return OutreachGroupAction.objects.create(group=group, account=account, kind=Kind.LEAVE)
    due_back = (
        OutreachGroup.objects.filter(recheck_at__lte=now)
        .exclude(state__in=(GroupState.FOUND, GroupState.CHECKING))
        .order_by("recheck_at")
        .first()
    )
    if due_back is not None:
        due_back.recheck_at = None
        due_back.save(update_fields=["recheck_at"])
        if due_back.state in (GroupState.DROPPED,) and not due_back.joined_at:
            decide.move(due_back, GroupState.FOUND, "recheck after the wait: the group may have changed, judged again", now=now)
    return None


def _plan_join(account: OutreachAccount, now: datetime) -> OutreachGroupAction | None:
    joins.roll_day(account, now)
    if joins.join_block(account, None, now):
        return None
    candidates = (
        OutreachGroup.objects.filter(state=GroupState.CHECKING, stopped=False, joined_at__isnull=True, score__gte=limits.MIN_SCORE_TO_JOIN)
        .filter(Q(account__isnull=True) | Q(account=account))
        .exclude(actions__kind=GroupActionKind.JOIN, actions__status__in=(GroupActionStatus.PENDING, GroupActionStatus.CLAIMED))
        .exclude(asked_admin_at__isnull=False)
        .exclude(actions__kind=GroupActionKind.JOIN, actions__status=GroupActionStatus.FAILED, actions__done_at__gte=now - READ_RETRY)
        .order_by("-score", "id")[:15]
    )
    from outreach.groupagent import learn

    group = max(candidates, key=lambda g: (g.score or 0) * learn.source_weight(g.found_by), default=None)
    if group is None:
        return None
    if joins.join_block(account, group, now):  # the group's own city may be asleep
        return None
    group.account = account
    group.save(update_fields=["account"])
    return OutreachGroupAction.objects.create(group=group, account=account, kind=GroupActionKind.JOIN)


def _plan_react(account: OutreachAccount, now: datetime) -> OutreachGroupAction | None:
    """A normal-looking visit between joins: open one of our groups, read it, mark it read, sometimes react to a message.

    Daytime of the group's city only, a gap between visits, a daily cap and one visit per group a day. Groups joined
    most recently go first, because a new member who never opens the group looks like what it is.
    """
    if joins.work_block(account, now):
        return None
    done = OutreachGroupAction.objects.filter(account=account, kind=GroupActionKind.REACT, status__in=(GroupActionStatus.PENDING, GroupActionStatus.CLAIMED, GroupActionStatus.DONE))
    if done.filter(due_at__gte=limits.day_start(now)).count() >= REACT_PER_DAY:
        return None
    last = done.order_by("-due_at").first()
    if last is not None and now - last.due_at < REACT_GAP:
        return None
    groups = OutreachGroup.objects.filter(account=account, stopped=False, joined_at__isnull=False, state__in=limits.LIVE_STATES).order_by("-joined_at")[:20]
    for group in groups:
        if not joins.daytime(now, group.city):
            continue
        if done.filter(group=group, due_at__gte=now - REACT_PER_GROUP).exists():
            continue
        text = json.dumps({"react": random.random() < REACT_CHANCE, "emoji": random.choice(REACT_EMOJI)}, ensure_ascii=False)
        return OutreachGroupAction.objects.create(group=group, account=account, kind=GroupActionKind.REACT, text=text, due_at=now)
    return None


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
