"""Group joins, per account, adaptive (Group Scout, Mohammad 2026-12-18).

Every account learns its own limit. It starts at 5 joins a day, goes up by 1 after 3 clean days (days with joins and no
Telegram limit) and drops back on any FloodWait or limit. Joins keep a human gap of 40 to 90 minutes and happen only in
the daytime of the group's city. On a FloodWait the account waits exactly what Telegram said plus a random margin, then
carries on by itself; the other accounts never wait for it. Nothing here works around a ban.
"""

from __future__ import annotations

import random
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.db.models import Q
from django.utils import timezone

from outreach.groupagent import decide, limits
from outreach.models import GroupActionKind, GroupActionStatus, GroupState, OutreachAccount, OutreachAccountEvent, OutreachGroup, OutreachGroupAction

START_CAP = 5
CAP_FLOOR = 3  # a limit never takes an account below this
CAP_CEILING = 20
CLEAN_DAYS_TO_RAISE = 3
GAP_MINUTES = (40, 90)
DAY_HOURS = (9, 21)  # local hours of the group's city in which joins and reactions happen
MARGIN_SECONDS = (60, 600)  # added to every FloodWait
TELEGRAM_CEILING = 500  # chats one account may be in
LEAVE_AT = 480  # dead and dropped groups are left before the ceiling is reached
JOIN_FLOOD = "JOIN_FLOOD"  # an account event; not one of the 14-day posting limits on purpose
ACCOUNT_TZ = "America/Toronto"
CITY_TZ = {
    "toronto": "America/Toronto",
    "montreal": "America/Toronto",
    "vancouver": "America/Vancouver",
    "berlin": "Europe/Berlin",
    "hamburg": "Europe/Berlin",
    "cologne": "Europe/Berlin",
}
HELD_STATES = (GroupState.JOINED, GroupState.TRIAL, GroupState.ACTIVE, GroupState.RESTING, GroupState.ASKED_ADMIN)


def local(now: datetime, city: str = "") -> datetime:
    return now.astimezone(ZoneInfo(CITY_TZ.get((city or "").strip().lower(), ACCOUNT_TZ)))


def daytime(now: datetime, city: str = "") -> bool:
    return DAY_HOURS[0] <= local(now, city).hour < DAY_HOURS[1]


def held(account: OutreachAccount) -> int:
    return OutreachGroup.objects.filter(account=account, state__in=HELD_STATES).count()


def roll_day(account: OutreachAccount, now: datetime) -> None:
    """On a new local day: a day with joins and no limit counts as clean; 3 clean days raise the cap by 1."""
    today = local(now).date()
    if account.join_day == today:
        return
    if account.join_day is not None:
        start = datetime.combine(account.join_day, datetime.min.time(), tzinfo=ZoneInfo(ACCOUNT_TZ))
        end = start + timedelta(days=1)
        joined = OutreachGroupAction.objects.filter(account=account, kind=GroupActionKind.JOIN, status="done", done_at__gte=start, done_at__lt=end).exists()
        limited = account.events.filter(code=JOIN_FLOOD, created_at__gte=start, created_at__lt=end).exists()
        if joined and not limited:
            account.join_clean_days += 1
            if account.join_clean_days >= CLEAN_DAYS_TO_RAISE:
                account.join_clean_days = 0
                account.join_cap = min(CAP_CEILING, (account.join_cap or START_CAP) + 1)
        elif limited:
            account.join_clean_days = 0
    account.join_day = today
    account.save(update_fields=["join_cap", "join_clean_days", "join_day"])


def paused(account: OutreachAccount, now: datetime) -> bool:
    return bool(account.join_paused_until and account.join_paused_until > now)


def join_block(account: OutreachAccount, group: OutreachGroup | None, now: datetime) -> str:
    """Why this account may not join now, or "". Joining needs no clean SpamBot or posting date: only posting does."""
    if not limits.can_read(account) or account.name not in limits.GROUP_ACCOUNTS:
        return "not_a_group_account"
    if account.paused_until and account.paused_until > now:
        return "account_paused"
    if paused(account, now):
        return "join_paused"
    if account.next_join_at and account.next_join_at > now:
        return "join_gap"
    if not daytime(now, group.city if group else ""):
        return "night"
    cap = account.join_cap or START_CAP
    if OutreachGroupAction.objects.filter(
        account=account, kind=GroupActionKind.JOIN, status__in=limits.SPENT, created_at__gte=now - timedelta(hours=24)
    ).count() >= cap:
        return "joins_per_day"
    if held(account) >= TELEGRAM_CEILING - 5:
        return "chat_ceiling"
    return ""


def joined(account: OutreachAccount, now: datetime) -> None:
    """A join happened: the human gap before the next one starts."""
    account.next_join_at = now + timedelta(minutes=random.randint(*GAP_MINUTES))
    account.save(update_fields=["next_join_at"])


def flood(account: OutreachAccount, seconds: int, where: str, now: datetime) -> datetime:
    """Telegram said wait `seconds`: this account alone waits that long plus a random margin, its cap drops, it resumes by itself."""
    margin = random.randint(*MARGIN_SECONDS)
    until = now + timedelta(seconds=max(0, int(seconds)) + margin)
    if account.join_paused_until and account.join_paused_until > until:
        until = account.join_paused_until
    before = account.join_cap or START_CAP
    account.join_paused_until = until
    account.join_cap = max(CAP_FLOOR, before - 2)
    account.join_clean_days = 0
    account.save(update_fields=["join_paused_until", "join_cap", "join_clean_days"])
    detail = f"{where}: wait {seconds}s + {margin}s margin, back at {until.isoformat()}, cap {before} -> {account.join_cap}"
    OutreachAccountEvent.objects.create(account=account, code=JOIN_FLOOD, detail=detail[:300], actor="rule:group_scout")
    decide.health(f"group_flood_{account.name}", detail)
    return until


def leave_candidates(account: OutreachAccount, limit: int = 5) -> list[OutreachGroup]:
    """Groups to leave first when the account nears the chat ceiling: dropped ones, then groups that went quiet."""
    return list(
        OutreachGroup.objects.filter(account=account, joined_at__isnull=False)
        .exclude(state__in=(GroupState.ACTIVE, GroupState.TRIAL))
        .filter(Q(state=GroupState.DROPPED) | Q(alive=False))
        .order_by("state_at")[:limit]
    )


# Everything a worker does with Telegram except writing: a FloodWait there pauses only this account, for exactly the wait.
PAUSE_KINDS = (
    GroupActionKind.SEARCH,
    GroupActionKind.READ,
    GroupActionKind.JOIN,
    GroupActionKind.SCAN,
    GroupActionKind.CHECK,
    GroupActionKind.LEAVE,
    GroupActionKind.REACT,
    GroupActionKind.RECOMMEND,
    GroupActionKind.RESEARCH,
    GroupActionKind.ADDLIST,
    GroupActionKind.ADMIN_CHECK,
)


def flood_seconds(error: str) -> int:
    """`flood:FloodWaitError:123` -> 123; a limit with no number counts as 15 minutes."""
    found = re.search(r"(\d+)\s*$", error or "")
    return int(found.group(1)) if found else 900


def flood_done(action: OutreachGroupAction, error: str, now: datetime) -> str:
    action.status = GroupActionStatus.FAILED
    action.error = error[:200]
    action.done_at = now
    action.save(update_fields=["status", "error", "done_at"])
    flood(action.account, flood_seconds(error), f"{action.kind}", now)
    return "account_paused"


def work_block(account: OutreachAccount, now: datetime) -> str:
    """The account is waiting out a FloodWait: it does nothing in groups until the wait and margin have passed."""
    return "join_paused" if paused(account, now) else ""


def now() -> datetime:
    return timezone.now()
