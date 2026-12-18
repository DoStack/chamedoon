"""Every cap of the source scout in one place. A cap that says wait means wait."""

from __future__ import annotations

from datetime import datetime, timedelta

from django.utils import timezone

from outreach.groupagent import limits
from outreach.models import (
    CandidateState,
    GroupActionKind,
    GroupActionStatus,
    OutreachAccount,
    OutreachGroupAction,
    OutreachSettings,
    ScoutDaily,
    SourceCandidate,
    SourceEvent,
)

# Only these two accounts may read for the scout or join a private group. Never @Mbigdeli, never monis.
READERS = frozenset({"niloofar", "sara"})
NEVER = frozenset({"monis", "mbigdeli"})
HARD_TRIALS_PER_DAY = 3  # the brief's ceilings: a setting can lower these, never raise them
HARD_MAX_TRIALS = 15
HARD_TRIAL_REVIEW_PCT = 20
SEARCH_QUERIES_MAX = 30  # one scout search a day, under the worker's own cap of 40 queries a task
READS_PER_ACCOUNT_DAY = 25
SPENT = (GroupActionStatus.DONE, GroupActionStatus.CLAIMED)
SCOUT_KINDS = (GroupActionKind.SCOUT_SEARCH, GroupActionKind.SCOUT_READ, GroupActionKind.SCOUT_JOIN)


def now() -> datetime:
    return timezone.now()


def today(at: datetime | None = None):
    return (at or now()).date()


def daily(at: datetime | None = None) -> ScoutDaily:
    row, _ = ScoutDaily.objects.get_or_create(day=today(at))
    return row


def bump(field: str, amount: int = 1, at: datetime | None = None) -> None:
    row = daily(at)
    ScoutDaily.objects.filter(pk=row.pk).update(**{field: getattr(row, field) + amount})


def log(candidate: SourceCandidate | None, kind: str, reason: str = "", *, from_state: str = "", to_state: str = "", actor: str = "scout") -> SourceEvent:
    return SourceEvent.objects.create(candidate=candidate, kind=kind[:24], from_state=from_state[:16], to_state=to_state[:16], reason=reason[:400], actor=actor[:64])


def move(candidate: SourceCandidate, state: str, reason: str, *, kind: str = "state", actor: str = "scout", at: datetime | None = None) -> None:
    before = candidate.state
    candidate.state = state
    candidate.reason = reason[:300]
    fields = ["state", "reason", "updated_at"]
    if state == CandidateState.OFF:
        candidate.off_at = at or now()
        fields.append("off_at")
    candidate.save(update_fields=fields)
    log(candidate, kind, reason, from_state=before, to_state=state, actor=actor)


def paused(row: OutreachSettings, at: datetime | None = None) -> str:
    """Why the whole scout waits now ("" when it runs): switched off, or paused after a judge endpoint failure."""
    if not row.scout_enabled:
        return "switch_off"
    if row.scout_paused_until and row.scout_paused_until > (at or now()):
        return "paused:" + (row.scout_pause_reason or "judge")[:60]
    return ""


def pause(row: OutreachSettings, reason: str, *, hours: int = 2, at: datetime | None = None) -> None:
    at = at or now()
    row.scout_paused_until = at + timedelta(hours=hours)
    row.scout_pause_reason = reason[:200]
    row.save(update_fields=["scout_paused_until", "scout_pause_reason"])
    log(None, "paused", reason, actor="scout")


def reader_block(account: OutreachAccount, at: datetime) -> str:
    """Why this account may not do scout work now, or "" when it may. Flood holds and pauses of the group lane apply too."""
    name = account.name.lower()
    if name in NEVER or name not in READERS:
        return "not_a_scout_reader"
    if not (account.enabled and account.session_ok):
        return "account_off"
    if account.paused_until and account.paused_until > at:
        return "account_paused"
    if not limits.limit_free(account, at):
        return "limited_within_14_days"
    return ""


def joins_today(account: OutreachAccount, at: datetime) -> int:
    return OutreachGroupAction.objects.filter(account=account, kind=GroupActionKind.SCOUT_JOIN, status__in=SPENT, created_at__gte=at - timedelta(hours=24)).count()


def join_block(account: OutreachAccount, row: OutreachSettings, at: datetime) -> str:
    if joins_today(account, at) >= min(row.scout_joins_per_day, 1):  # never above 1 a day each, whatever the setting says
        return "joins_per_day"
    return ""


def reads_today(account: OutreachAccount, at: datetime) -> int:
    return OutreachGroupAction.objects.filter(account=account, kind=GroupActionKind.SCOUT_READ, status__in=SPENT, created_at__gte=at - timedelta(hours=24)).count()


def trials_now() -> int:
    return SourceCandidate.objects.filter(state=CandidateState.TRIAL).count()


def trial_room(row: OutreachSettings, at: datetime | None = None) -> int:
    """How many trials may start now: the day's cap and the cap on trials at once, whichever is smaller."""
    started = SourceCandidate.objects.filter(trial_started_at__gte=(at or now()) - timedelta(hours=24)).count()
    return max(0, min(min(row.scout_trials_per_day, HARD_TRIALS_PER_DAY) - started, min(row.scout_max_trials, HARD_MAX_TRIALS) - trials_now()))


def tokens_left(row: OutreachSettings, at: datetime | None = None) -> int:
    return max(0, row.scout_judge_tokens_per_day - daily(at).tokens)
