"""Every limit of the group agent in one place. None of them may be worked around: when a limit says wait, the agent waits."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone

from django.utils import timezone

from outreach.models import GroupActionKind, GroupActionStatus, GroupState, OutreachAccount, OutreachAccountEvent, OutreachGroup, OutreachGroupAction, OutreachSettings

# Accounts (Mohammad, 2026-12-17): sara and saeid take the group job; monis never; fateme and niloofar stay on first messages.
GROUP_ACCOUNTS = frozenset({"sara", "saeid"})
NEVER_GROUP_ACCOUNTS = frozenset({"monis"})
# Both were limited on 2026-12-14: no post before 2026-12-28, whatever the events say. Reading and searching are allowed before.
NOT_POSTING_BEFORE = datetime(2026, 12, 28, tzinfo=dt_timezone.utc)
CLEAN_FOR = timedelta(days=14)  # no limit event in this long, and a clean SpamBot answer, before an account posts or joins
SPAMBOT_FRESH = timedelta(days=3)
LIMIT_EVENT_CODES = ("PEER_FLOOD", "PEER_FLOOD_FREE", "FLOOD_WAIT", "LIMITED_BY_ADMIN", "GROUP_LIMIT")
GROUP_LIMIT = "GROUP_LIMIT"  # an account event: Telegram limited this account while it worked in groups

JOINS_PER_DAY = 1
JOINS_PER_WEEK = 3
FIRST_POST_AFTER_JOIN = timedelta(days=7)
POST_PER_GROUP = timedelta(days=7)  # one reply or post per group per week
POSTS_PER_ACCOUNT_DAY = 2
POST_GAP = timedelta(hours=2)
REPLIES_PER_ACCOUNT_DAY = 5
DELETIONS_TO_STOP = 3
DELETION_WINDOW = timedelta(days=7)
STOP_FOR = timedelta(days=7)
ADMIN_WAIT = timedelta(days=7)
CLAIM_TIMEOUT = timedelta(minutes=20)
MIN_SCORE_TO_JOIN = 50
MAX_READ_TRIES = 3
# Survival checks after a post: 10 minutes, 24 hours, 48 hours.
CHECK_AFTER = {1: timedelta(minutes=10), 2: timedelta(hours=24), 3: timedelta(hours=48)}
POSTS_BEFORE_VERDICT = 2  # posts with no opens before the version is changed, or the group dropped

LIVE_STATES = (GroupState.JOINED, GroupState.TRIAL, GroupState.ACTIVE, GroupState.RESTING)
POSTING_KINDS = (GroupActionKind.POST, GroupActionKind.REPLY)
SPENT = (GroupActionStatus.DONE, GroupActionStatus.CLAIMED)


def day_start(now: datetime) -> datetime:
    return now - timedelta(hours=24)


def can_read(account: OutreachAccount) -> bool:
    """Search and read: any group-job account that is switched on and logged in."""
    return bool(account.job_groups and account.name not in NEVER_GROUP_ACCOUNTS and account.enabled and account.session_ok)


def limit_free(account: OutreachAccount, now: datetime) -> bool:
    return not account.events.filter(code__in=LIMIT_EVENT_CODES, created_at__gte=now - CLEAN_FOR).exists()


def spambot_clean(account: OutreachAccount, now: datetime) -> bool:
    last = account.events.filter(code="SPAMBOT", created_at__gte=now - SPAMBOT_FRESH).first()
    return bool(last and last.detail.strip().lower().startswith("free"))


def post_block(account: OutreachAccount, now: datetime) -> str:
    """Why this account may not join or post now, or "" when it may."""
    if not can_read(account):
        return "not_a_group_account"
    if account.name not in GROUP_ACCOUNTS:
        return "not_a_group_account"
    if now < NOT_POSTING_BEFORE:
        return "not_before_2026_12_28"
    if account.paused_until and account.paused_until > now:
        return "account_paused"
    if not limit_free(account, now):
        return "limited_within_14_days"
    if not spambot_clean(account, now):
        return "spambot_not_clean"
    return ""


def settings_block(now: datetime) -> str:
    """Why no group may be touched at all now: the master switch, or the 7-day stop after 3 deletions."""
    row = OutreachSettings.load()
    if not row.groups_enabled:
        return "switch_off"
    if row.groups_paused_until and row.groups_paused_until > now:
        return "stopped_3_deleted"
    return ""


def restart_block(now: datetime) -> str:
    """After a stop ended, one trial post first: nothing more until it has survived 24 hours."""
    row = OutreachSettings.load()
    since = row.groups_restart_at
    if not since:
        return ""
    posts = OutreachGroupAction.objects.filter(kind__in=POSTING_KINDS, status__in=SPENT, created_at__gte=since)
    first = posts.order_by("created_at").first()
    if first is None:
        return ""
    survived = first.checks.filter(stage__gte=2, alive=True).exists()
    return "" if survived else "restart_trial_waits"


def account_counts(account: OutreachAccount, now: datetime) -> dict:
    spent = OutreachGroupAction.objects.filter(account=account, status__in=SPENT, created_at__gte=day_start(now))
    posts = spent.filter(kind=GroupActionKind.POST)
    last = OutreachGroupAction.objects.filter(account=account, kind__in=POSTING_KINDS, status__in=SPENT).order_by("-created_at").first()
    return {
        "posts": posts.count(),
        "replies": spent.filter(kind=GroupActionKind.REPLY).count(),
        "last_at": last.created_at if last else None,
    }


def action_block(account: OutreachAccount, kind: str, now: datetime) -> str:
    """Account-level limits for one reply or post."""
    counts = account_counts(account, now)
    if counts["last_at"] and now - counts["last_at"] < POST_GAP and kind == GroupActionKind.POST:
        return "post_gap_2h"
    if kind == GroupActionKind.POST and counts["posts"] >= POSTS_PER_ACCOUNT_DAY:
        return "posts_per_day"
    if kind == GroupActionKind.REPLY and counts["replies"] >= REPLIES_PER_ACCOUNT_DAY:
        return "replies_per_day"
    return ""


def group_block(group: OutreachGroup, now: datetime) -> str:
    if group.stopped:
        return "group_stopped"
    if group.state not in (GroupState.JOINED, GroupState.ACTIVE, GroupState.RESTING):
        return "group_state_" + group.state
    if not group.joined_at or now - group.joined_at < FIRST_POST_AFTER_JOIN:
        return "first_post_after_7_days"
    last = OutreachGroupAction.objects.filter(group=group, kind__in=POSTING_KINDS, status__in=SPENT).order_by("-created_at").first()
    if last and now - last.created_at < POST_PER_GROUP:
        return "one_per_week"
    return ""


def join_block(account: OutreachAccount, now: datetime) -> str:
    joins = OutreachGroupAction.objects.filter(account=account, kind=GroupActionKind.JOIN, status__in=SPENT)
    if joins.filter(created_at__gte=now - timedelta(hours=24)).count() >= JOINS_PER_DAY:
        return "joins_per_day"
    if joins.filter(created_at__gte=now - timedelta(days=7)).count() >= JOINS_PER_WEEK:
        return "joins_per_week"
    return ""


def now() -> datetime:
    return timezone.now()
