"""The day's forwards of the ad lane: which post kind goes into which group, and when.

Kinds are the post types our channels already publish (CONTENT-SPEC 2.1, 2.3, 2.5): single, three, demand (home posts),
weekly (market report), country (country weekly). Always the newest SENT post of that kind in the group's own channel.
Rotation: a group never gets yesterday's kind again while another is available; then the kind it got least; then the kind the
lane sent least on this weekday. Once a winner is decided (adgroups.winner) only the winner goes out.
Timing: one forward per group per local day, between WINDOW_START and WINDOW_END on the group's clock (quiet hours outside),
at least GAP_ALL between any two forwards and GAP_CHANNEL between two of the same channel.
Mohammad 2026-12-18: at most ONE message per group per day, but EVERY active group gets one every day. The (group, day) row is
unique and every retry reuses that row, so a day can never send twice. A day lost to a failure (group refuses videos, monis cannot
write) or to a hold is retried the same day: another post kind, then another account (sara, saeid); a day lost to a hold is sent
after the hold ends, while the group's window (until WINDOW_END local) is still open. Past the window the row expires.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.db.models import Count
from django.utils import timezone

from adminyar.models import AdForward, AdForwardStatus, AdLaneState, TargetGroup

KINDS = ("single", "three", "demand", "weekly", "country")
FRESH_DAYS = 21  # a post older than this is not "the newest post of that kind" any more
WINDOW_START, WINDOW_END = 10, 20  # local hours: forwards go out inside this
GAP_ALL = timedelta(minutes=15)
GAP_CHANNEL = timedelta(hours=3)  # one post reaches one group at a time: the 1 h view reading of a forward stays clean (was 90 min)
CLAIM_GAP = timedelta(minutes=10)  # the worker never takes a second forward within this of the last one
LOST_AFTER = timedelta(minutes=30)  # claimed, no result: counted failed, never retried (a double forward is worse)
USED = (AdForwardStatus.PENDING, AdForwardStatus.CLAIMED, AdForwardStatus.SENT)
GAP_LOOSE = timedelta(minutes=10)  # when the day is running out the gaps shrink to this (the claim gap still keeps forwards apart)
LATE_PLAN = timedelta(minutes=10)  # nothing is planned or retried inside the last minutes of a group's window
BLOCK_DAYS = 14  # an account that cannot write in a group is tried there again after this
FALLBACK_PER_DAY = 1  # every account but the lane account: at most one ad forward a day each
# A pause with one of these reasons comes from first messages to strangers (DM). It does not stop a forward into a group the account already
# joined (Mohammad 2026-12-19: when an account is paused, the others try; and a DM-only pause must not keep that account out). A pause for
# console pause, an ad-lane stop (a write error in a group), a lane stop or "group posting held" still stops the group forwards.
DM_ONLY_HOLDS = ("PEER_FLOOD", "PEER_FLOOD_FREE", "FLOOD_WAIT")
# the media each kind carries (CONTENT-SPEC 2.1, 2.3, 2.5): a group that refuses it never gets that kind
KIND_MEDIA = {"single": "photo", "three": "photo", "demand": "text", "weekly": "video", "country": "video"}
MEDIA_WORDS = {"videos": {"video"}, "video": {"video"}, "roundvideos": {"video"}, "photos": {"photo"}, "photo": {"photo"}, "plain": {"text"}, "text": {"text"},
               "media": {"video", "photo"}}


def group_tz(group: TargetGroup) -> ZoneInfo:
    try:
        return ZoneInfo(group.ad_tz or "America/Toronto")
    except Exception:  # noqa: BLE001 - a typo in the tz never stops the lane
        return ZoneInfo("America/Toronto")


def scope(channel) -> str:
    """The country a channel belongs to (winners are decided per country)."""
    return (channel.country or "").upper() or "ALL"


def available(channel, now: datetime | None = None) -> dict[str, tuple[list[int], datetime]]:
    """kind -> (message ids, sent_at) of the newest sent post of that kind in this channel, fresh enough."""
    from home.models import FeedPostStatus, HomeContentPost, HomeFeedPost

    now = now or timezone.now()
    since = now - timedelta(days=FRESH_DAYS)
    out: dict[str, tuple[list[int], datetime]] = {}

    def ids(post) -> list[int]:
        found = [int(i) for i in (post.message_ids or []) if i] or ([int(post.message_id)] if post.message_id else [])
        return found

    for post in HomeFeedPost.objects.filter(channel=channel, status=FeedPostStatus.SENT, sent_at__gte=since).order_by("-sent_at"):
        if post.kind in KINDS and post.kind not in out and ids(post):
            out[post.kind] = (ids(post), post.sent_at)
    for post in HomeContentPost.objects.filter(channel=channel, sent_at__gte=since, kind__in=["weekly", "country"]).order_by("-sent_at"):
        if post.kind not in out and ids(post):
            out[post.kind] = (ids(post), post.sent_at)
    return out


def winner_for(channel, state: AdLaneState, now: datetime) -> str:
    """The decided kind for this channel's country, "" while every kind rotates (no winner yet, or a re-test runs)."""
    if state.retest_until and state.retest_until > now:
        return ""
    won = state.winner or {}
    return won.get(scope(channel)) or won.get("ALL") or ""


def refused_media(group: TargetGroup) -> set[str]:
    return {str(m) for m in (group.ad_refused or [])}


def choose_kind(group: TargetGroup, options: dict, state: AdLaneState, day, now: datetime, planned: list[tuple[str, str]] | None = None,
                exclude: set[str] | frozenset[str] = frozenset()) -> str:
    """The kind this group gets on `day`. `options` = available(). `planned` = (scope, kind) already planned for that day in this run.
    `exclude` = kinds not to use (already tried today). Kinds whose media the group refuses are never chosen."""
    refused = refused_media(group)
    options = {k: v for k, v in options.items() if k not in exclude and KIND_MEDIA.get(k) not in refused}
    if not options:
        return ""
    won = winner_for(group.channel, state, now)
    if won and won in options:
        return won
    own = {row["kind"]: row["n"] for row in AdForward.objects.filter(group=group, status__in=USED).values("kind").annotate(n=Count("id"))}
    last = (
        AdForward.objects.filter(group=group, status__in=USED, day__lt=day).order_by("-day").values_list("kind", flat=True).first() or ""
    )
    weekday = {
        row["kind"]: row["n"]
        for row in AdForward.objects.filter(status__in=USED, day__week_day=(day.isoweekday() % 7) + 1).values("kind").annotate(n=Count("id"))
    }
    today_here = {}
    for sc, kind in planned or []:
        if sc == scope(group.channel):
            today_here[kind] = today_here.get(kind, 0) + 1

    def key(kind: str):
        return (kind == last, own.get(kind, 0), today_here.get(kind, 0), weekday.get(kind, 0), (KINDS.index(kind) + group.pk + day.toordinal()) % len(KINDS))

    return min(options, key=key)


def _free(at: datetime, channel_id: int, taken: list[tuple[datetime, int]], loose: bool = False) -> bool:
    for when, ch in taken:
        gap = GAP_LOOSE if loose else (GAP_CHANNEL if ch == channel_id else GAP_ALL)
        if abs(when - at) < gap:
            return False
    return True


def find_slot(at: datetime, channel_id: int, taken: list[tuple[datetime, int]], end: datetime) -> datetime | None:
    """First free time from `at` before `end`: full gaps first, then the shorter ones when the day is running out."""
    for loose in (False, True):
        slot = at
        while slot < end and not _free(slot, channel_id, taken, loose):
            slot += timedelta(minutes=5)
        if slot < end:
            return slot
    return None


# --- the group's day ------------------------------------------------------------------
def day_window(group: TargetGroup, now: datetime):
    """(local now, local date, window start, window end) on the group's clock."""
    local = now.astimezone(group_tz(group))
    return (
        local,
        local.date(),
        local.replace(hour=WINDOW_START, minute=0, second=0, microsecond=0),
        local.replace(hour=WINDOW_END, minute=0, second=0, microsecond=0),
    )


def window_open(group: TargetGroup, day, now: datetime) -> bool:
    """True when `day` is the group's local today and its window has not closed."""
    local, today, _start, end = day_window(group, now)
    return day == today and local < end


# --- accounts: holds, blocks, daily cap ---------------------------------------------------
def account_hold(account: str, state: AdLaneState, now: datetime, joining: bool = False) -> str:
    """"" when the account may forward now, else why not (hold, disabled, logged out). A DM-only pause (DM_ONLY_HOLDS) does not stop forwards;
    it still stops joining a new group (`joining`)."""
    if account == state.account and state.account_stop_until and state.account_stop_until > now:
        return f"{account} hold until {state.account_stop_until:%Y-%m-%d %H:%M} UTC"
    from outreach.models import OutreachAccount

    row = OutreachAccount.objects.filter(name=account).first()
    if row is None:
        return "" if account == state.account else f"{account} has no outreach account"
    if not row.enabled:
        return f"{account} is switched off"
    if not row.session_ok:
        return f"{account} is logged out"
    if row.paused_until and row.paused_until > now and (joining or (row.pause_reason or "") not in DM_ONLY_HOLDS):
        return f"{account} paused until {row.paused_until:%Y-%m-%d %H:%M} UTC ({row.pause_reason or 'pause'})"
    held = group_post_held(row, now)
    if held:
        return f"{account} group posting held ({held})"
    return ""


def group_post_held(account, now: datetime) -> str:
    """Why this account may not write in groups now, "" when it may. sara and saeid are held by the group-post rule (no posting before
    2026-12-28, then 14 days without a limit event and a clean SpamBot): a forward from them only ends in USER_BANNED_IN_CHANNEL, so a
    held account is never a sender or a backup. Other accounts are not held by it."""
    from outreach.groupagent import limits

    if account.name not in limits.GROUP_ACCOUNTS:
        return ""
    return limits.post_block(account, now)


def blocked_accounts(group: TargetGroup, now: datetime) -> dict[str, str]:
    """{account: "why (date)"} of the accounts that cannot write in this group and were seen so in the last BLOCK_DAYS."""
    out = {}
    for account, note in (group.ad_blocked or {}).items():
        day_text, _sep, why = str(note).partition(":")
        try:
            seen = datetime.fromisoformat(day_text).date()
        except ValueError:
            continue
        if (now.date() - seen).days <= BLOCK_DAYS:
            out[str(account)] = f"{why or 'cannot write'} ({day_text})"
    return out


def toronto_day_range(now: datetime) -> tuple[datetime, datetime]:
    tz = ZoneInfo("America/Toronto")
    start = now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def fallback_used_today(account: str, due: datetime, exclude_pk: int | None = None) -> int:
    start, end = toronto_day_range(due)
    qs = AdForward.objects.filter(account=account, status__in=USED, due_at__gte=start, due_at__lt=end)
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    return qs.count()


def members_of(group: TargetGroup, state: AdLaneState | None = None) -> list[str]:
    """Accounts that can write in this group, in ACCOUNTS order: joined (AdMember, can write), the lane account unless a row says it
    cannot, and any account that already forwarded there. Banned or no-write members are never in it."""
    from adminyar.adgroups import ACCOUNTS
    from adminyar.models import AdMember

    state = state or AdLaneState.load()
    rows = {m.account: m for m in AdMember.objects.filter(group=group)}
    found = {a for a, m in rows.items() if m.state == "member" and m.can_write}
    if state.account not in rows:
        found.add(state.account)
    for account in AdForward.objects.filter(group=group, status=AdForwardStatus.SENT).values_list("account", flat=True).distinct():
        if account not in rows or rows[account].state not in ("banned", "no_write"):
            found.add(account)
    return [a for a in ACCOUNTS if a in found]


def account_load(account: str, due: datetime, exclude_pk: int | None = None) -> int:
    return fallback_used_today(account, due, exclude_pk)


def failed_today(row: AdForward | None) -> dict[str, str]:
    """{account: error} of the accounts that already failed with a write error in this group's day row. Never tried again the same day
    (a media refusal is not one: that account still tries another post kind)."""
    from adminyar.adgroups import results

    out: dict[str, str] = {}
    for t in (row.tries or []) if row is not None else []:
        error = str(t.get("error", ""))
        if results.code_of(error) in (*results.ACCOUNT_FAILS, *results.ACCOUNT_STOPS):
            out[str(t.get("account", ""))] = error[:40]
    return out


def account_report(group: TargetGroup, state: AdLaneState, now: datetime, row: AdForward | None = None) -> list[dict]:
    """Every ad account, one line each: {account, status, why}. status: "tried" (it failed here today), "skipped" (it could not take the send),
    "ok" (it could). Stored on a send that found no account, so Pulse can say who was tried and why each one was left out."""
    from adminyar.adgroups import ACCOUNTS

    members, blocked, failed = set(members_of(group, state)), blocked_accounts(group, now), failed_today(row)
    out = []
    for account in ACCOUNTS:
        if account in failed:
            out.append({"account": account, "status": "tried", "why": failed[account]})
        elif account not in members:
            out.append({"account": account, "status": "skipped", "why": "not a member of the group"})
        elif account in blocked:
            out.append({"account": account, "status": "skipped", "why": f"blocked in the group: {blocked[account]}"})
        else:
            hold = account_hold(account, state, now)
            if hold:
                out.append({"account": account, "status": "skipped", "why": hold})
            elif account != state.account and fallback_used_today(account, now, row.pk if row else None) >= FALLBACK_PER_DAY:
                out.append({"account": account, "status": "skipped", "why": f"daily cap reached ({FALLBACK_PER_DAY} a day, already forwarded today)"})
            else:
                out.append({"account": account, "status": "ok", "why": ""})
    return out


def eligible_accounts(group: TargetGroup, state: AdLaneState, now: datetime, row: AdForward | None = None) -> tuple[list[str], list[str]]:
    """(accounts that may send into this group now, why the others cannot)."""
    blocked = blocked_accounts(group, now)
    failed = failed_today(row)
    ok: list[str] = []
    reasons: list[str] = []
    for account in members_of(group, state):
        if account in blocked:
            reasons.append(f"{account}: {blocked[account]}")
            continue
        if account in failed:
            reasons.append(f"{account}: tried today, {failed[account]}")
            continue
        hold = account_hold(account, state, now)
        if hold:
            reasons.append(hold)
            continue
        if account != state.account and fallback_used_today(account, now, row.pk if row else None) >= FALLBACK_PER_DAY:
            reasons.append(f"{account} already forwarded today")
            continue
        ok.append(account)
    return ok, reasons


def pick_account(group: TargetGroup, state: AdLaneState, now: datetime, row: AdForward | None = None) -> tuple[str, str]:
    """(account, "") that forwards into this group today, or ("", why not). Round robin over the member accounts that can send now:
    least forwards planned today first, then a rotation by group and day. A held, banned or blocked account is skipped, never forced."""
    from adminyar.adgroups import ACCOUNTS

    ok, reasons = eligible_accounts(group, state, now, row)
    if not ok:
        if not members_of(group, state):
            reasons.append("no member account in the group")
        return "", "; ".join(reasons)[:150]
    day = now.date().toordinal()
    best = min(ok, key=lambda a: (account_load(a, now, row.pk if row else None), (ACCOUNTS.index(a) + group.pk + day) % len(ACCOUNTS)))
    return best, ""


def backups_of(group: TargetGroup, state: AdLaneState, now: datetime, primary: str = "") -> list[str]:
    """Member accounts other than the primary that could take the send over (not blocked, not on hold)."""
    blocked = blocked_accounts(group, now)
    return [a for a in members_of(group, state) if a != primary and a not in blocked and not account_hold(a, state, now)]


def all_blocked(group: TargetGroup, state: AdLaneState, now: datetime) -> bool:
    """True when no member account is left that is not blocked or banned (a hold only waits; it is not a block)."""
    blocked = blocked_accounts(group, now)
    return not [a for a in members_of(group, state) if a not in blocked]


def block_note(group: TargetGroup, now: datetime) -> str:
    return "; ".join(f"{a}: {w}" for a, w in blocked_accounts(group, now).items())


def rebalance(row: AdForward, group: TargetGroup, state: AdLaneState, now: datetime) -> bool:
    """A waiting send whose account cannot send any more (hold, ban, block, left the group) goes to the next member the same day.
    The row is the same one: a day never sends twice. A held account is never forced. True when the account changed."""
    if row.status != AdForwardStatus.PENDING:
        return False
    ok, _why = eligible_accounts(group, state, now, row)
    if row.account in ok:
        return False
    account, _why = pick_account(group, state, now, row)
    if not account or account == row.account:
        return False
    row.account = account
    row.save(update_fields=["account"])
    return True


# --- planning ---------------------------------------------------------------------------
REVIVE_CANCELLED = ("group stopped", "hold", "day missed", "lane")


def _expire(now: datetime) -> None:
    """A waiting forward whose group-local day is over (or whose window closed) is not sent late: expired, never a double."""
    for row in AdForward.objects.filter(status=AdForwardStatus.PENDING).select_related("group"):
        if not window_open(row.group, row.day, now):
            row.status, row.error = AdForwardStatus.CANCELLED, "expired: day over"
            row.save(update_fields=["status", "error"])


def _kind_for(group, state, now, day, planned, exclude=frozenset()):
    options = available(group.channel, now)
    kind = choose_kind(group, options, state, day, now, planned, exclude)
    return (kind, options[kind][0]) if kind else ("", [])


def _revivable(row: AdForward) -> bool:
    from adminyar.adgroups import results

    if row.status == AdForwardStatus.CANCELLED:
        return any(word in (row.error or "") for word in REVIVE_CANCELLED)
    if row.status == AdForwardStatus.FAILED:
        return results.retry_class(row.error) != "" and (results.retry_class(row.error) != "media" or len(row.tries or []) < results.MAX_TRIES)
    return False


def plan_day(now: datetime | None = None) -> list[AdForward]:
    """Plan today's forward (group's local day) for every active ad group that has none yet, and put a lost day back in the plan
    (hold ended, group no longer stopped, retryable failure). Safe to run every few minutes."""
    from adminyar.adgroups import results

    now = now or timezone.now()
    state = AdLaneState.load()
    made: list[AdForward] = []
    if not state.enabled:
        return made
    _expire(now)
    if state.paused_until and state.paused_until > now:
        return made  # the whole lane is paused: nothing is planned
    taken = [(r.due_at, r.channel_id) for r in AdForward.objects.filter(due_at__gte=now - timedelta(hours=12), due_at__lte=now + timedelta(hours=36)).exclude(status__in=[AdForwardStatus.CANCELLED, AdForwardStatus.FAILED])]
    planned: dict = {}
    groups = list(TargetGroup.objects.filter(ad_allowed=True, ad_status="active").select_related("channel").order_by("pk"))
    for index, group in enumerate(groups):
        local, day, start, end = day_window(group, now)
        if local >= end - LATE_PLAN:
            continue  # too late today: tomorrow's tick plans it
        existing = AdForward.objects.filter(group=group, day=day).first()
        if existing is not None:
            if _revivable(existing):
                if results.revive(existing, now, taken, planned) and not existing.tries:
                    made.append(existing)  # a miss written earlier ("no account") that has an account now: counts as planned
            else:
                rebalance(existing, group, state, now)
            continue
        account, why = pick_account(group, state, now)
        if not account:
            # a hold or no free account: planned again when it frees up, while the window is open. Once the window is open the miss
            # is written down (a failed, retryable row) so the Forwards page says who was tried and why each was skipped.
            if local >= start and members_of(group, state):
                AdForward.objects.create(group=group, channel=group.channel, kind="", message_ids=[], day=day, due_at=now, account=state.account,
                                         status=AdForwardStatus.FAILED, done_at=now, error=f"no account: {why}"[:160], skips=account_report(group, state, now))
            continue
        kind, ids = _kind_for(group, state, now, day, planned.get(day, []))
        if not kind:
            continue
        # spread the groups over the window, then slide forward until the gaps hold
        slot = start + timedelta(minutes=(index * 37) % ((WINDOW_END - WINDOW_START) * 60 - 60))
        at = find_slot(max(slot, local + timedelta(minutes=2)), group.channel_id, taken, end)
        if at is None:
            continue
        row = AdForward.objects.create(group=group, channel=group.channel, kind=kind, message_ids=ids, day=day, due_at=at, account=account)
        taken.append((at, group.channel_id))
        planned.setdefault(day, []).append((scope(group.channel), kind))
        made.append(row)
    return made


# --- what the worker takes ---------------------------------------------------------
def lane_open(state: AdLaneState, now: datetime) -> str:
    """"" when forwards may go out, else the reason they cannot."""
    if not state.enabled:
        return "lane off"
    if state.paused_until and state.paused_until > now:
        return state.stop_reason or "lane paused"
    if state.account_stop_until and state.account_stop_until > now:
        return state.stop_reason or "account stopped"
    return ""


def can_work(account: str, state: AdLaneState, now: datetime, joining: bool = False) -> str:
    """"" when this account may take an ad task now, else why not. Replaces lane_open for the fallback accounts."""
    if not state.enabled:
        return "lane off"
    if state.paused_until and state.paused_until > now:
        return state.stop_reason or "lane paused"
    from adminyar.adgroups import ACCOUNTS

    if account not in ACCOUNTS:
        return "not an ad account"
    return account_hold(account, state, now, joining)


def has_due(account: str, now: datetime | None = None) -> bool:
    """True when a group forward is due for this account and it may do it today (agent priority 2026-12-18: group
    sends come before any first DM). Mirrors claim_next without claiming; never true for a lane that is stopped, an
    account on hold, or a fallback account that already forwarded today, so a DM is never held for work that cannot go."""
    now = now or timezone.now()
    state = AdLaneState.load()
    if can_work(account, state, now):
        return False
    if account != state.account and AdForward.objects.filter(account=account, status__in=[AdForwardStatus.CLAIMED, AdForwardStatus.SENT], done_at__gte=toronto_day_range(now)[0]).exists():
        return False
    due = AdForward.objects.filter(status=AdForwardStatus.PENDING, account=account, due_at__lte=now, group__ad_allowed=True, group__ad_status="active").select_related("group")
    return any(window_open(row.group, row.day, now) for row in due)


def claim_next(account: str, now: datetime | None = None) -> AdForward | None:
    """The next forward that is due, for this account. Marks it claimed. None when nothing is due or the account may not work."""
    now = now or timezone.now()
    state = AdLaneState.load()
    if can_work(account, state, now):
        return None
    for row in AdForward.objects.filter(status=AdForwardStatus.CLAIMED, claimed_at__lt=now - LOST_AFTER):
        row.status, row.error, row.done_at = AdForwardStatus.FAILED, "no result from the worker", now
        row.save(update_fields=["status", "error", "done_at"])
    if AdForward.objects.filter(status__in=[AdForwardStatus.CLAIMED, AdForwardStatus.SENT], done_at__gt=now - CLAIM_GAP).exists():
        return None
    if AdForward.objects.filter(status=AdForwardStatus.CLAIMED).exists():
        return None
    if account != state.account and AdForward.objects.filter(account=account, status__in=[AdForwardStatus.CLAIMED, AdForwardStatus.SENT], done_at__gte=toronto_day_range(now)[0]).exists():
        return None  # 1 ad forward a day for sara / saeid
    due = (
        AdForward.objects.filter(status=AdForwardStatus.PENDING, account=account, due_at__lte=now, group__ad_allowed=True, group__ad_status="active")
        .select_related("group", "channel")
        .order_by("due_at")
    )
    picked = []
    for row in due:
        if window_open(row.group, row.day, now):  # a day that is over is never sent late
            picked.append((day_window(row.group, now)[3], row.due_at, row.pk, row))
    if not picked:
        return None
    row = min(picked, key=lambda t: t[:3])[3]
    row.status, row.claimed_at = AdForwardStatus.CLAIMED, now
    row.save(update_fields=["status", "claimed_at"])
    return row
