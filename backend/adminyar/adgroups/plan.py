"""The day's forwards of the ad lane: which post kind goes into which group, and when.

Kinds are the post types our channels already publish (CONTENT-SPEC 2.1, 2.3, 2.5): single, three, demand (home posts),
weekly (market report), country (country weekly). Always the newest SENT post of that kind in the group's own channel.
Rotation: a group never gets yesterday's kind again while another is available; then the kind it got least; then the kind the
lane sent least on this weekday. Once a winner is decided (adgroups.winner) only the winner goes out.
Timing: one forward per group per local day, between WINDOW_START and WINDOW_END on the group's clock (quiet hours outside),
at least GAP_ALL between any two forwards and GAP_CHANNEL between two of the same channel.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.db.models import Count
from django.utils import timezone

from adminyar.adgroups import ACCOUNT
from adminyar.models import AdForward, AdForwardStatus, AdLaneState, TargetGroup

KINDS = ("single", "three", "demand", "weekly", "country")
FRESH_DAYS = 21  # a post older than this is not "the newest post of that kind" any more
WINDOW_START, WINDOW_END = 10, 20  # local hours: forwards go out inside this
GAP_ALL = timedelta(minutes=15)
GAP_CHANNEL = timedelta(minutes=90)
CLAIM_GAP = timedelta(minutes=10)  # the worker never takes a second forward within this of the last one
LOST_AFTER = timedelta(minutes=30)  # claimed, no result: counted failed, never retried (a double forward is worse)
USED = (AdForwardStatus.PENDING, AdForwardStatus.CLAIMED, AdForwardStatus.SENT)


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


def choose_kind(group: TargetGroup, options: dict, state: AdLaneState, day, now: datetime, planned: list[tuple[str, str]] | None = None) -> str:
    """The kind this group gets on `day`. `options` = available(). `planned` = (scope, kind) already planned for that day in this run."""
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


def _free(at: datetime, channel_id: int, taken: list[tuple[datetime, int]]) -> bool:
    for when, ch in taken:
        gap = GAP_CHANNEL if ch == channel_id else GAP_ALL
        if abs(when - at) < gap:
            return False
    return True


def plan_day(now: datetime | None = None) -> list[AdForward]:
    """Plan today's forward (group's local day) for every active ad group that has none yet. Safe to run every few minutes."""
    now = now or timezone.now()
    state = AdLaneState.load()
    made: list[AdForward] = []
    if not state.enabled:
        return made
    taken = [(r.due_at, r.channel_id) for r in AdForward.objects.filter(due_at__gte=now - timedelta(hours=12), due_at__lte=now + timedelta(hours=36)).exclude(status=AdForwardStatus.CANCELLED)]
    planned: dict = {}
    groups = list(TargetGroup.objects.filter(ad_allowed=True, ad_status="active").select_related("channel").order_by("pk"))
    for index, group in enumerate(groups):
        tz = group_tz(group)
        local = now.astimezone(tz)
        day = local.date()
        if AdForward.objects.filter(group=group, day=day).exists():
            continue
        start = local.replace(hour=WINDOW_START, minute=0, second=0, microsecond=0)
        end = local.replace(hour=WINDOW_END, minute=0, second=0, microsecond=0)
        if local >= end - timedelta(minutes=30):
            continue  # too late today: tomorrow's tick plans it
        options = available(group.channel, now)
        kind = choose_kind(group, options, state, day, now, planned.get(day, []))
        if not kind:
            continue
        # spread the groups over the window, then slide forward until the gaps hold
        slot = start + timedelta(minutes=(index * 37) % ((WINDOW_END - WINDOW_START) * 60 - 60))
        at = max(slot, local + timedelta(minutes=2))
        while at < end and not _free(at, group.channel_id, taken):
            at += timedelta(minutes=5)
        if at >= end:
            continue
        ids, _sent = options[kind]
        row = AdForward.objects.create(group=group, channel=group.channel, kind=kind, message_ids=ids, day=day, due_at=at, account=ACCOUNT)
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


def claim_next(account: str, now: datetime | None = None) -> AdForward | None:
    """The next forward that is due, for this account. Marks it claimed. None when nothing is due or the lane is stopped."""
    now = now or timezone.now()
    state = AdLaneState.load()
    if account != state.account or lane_open(state, now):
        return None
    for row in AdForward.objects.filter(status=AdForwardStatus.CLAIMED, claimed_at__lt=now - LOST_AFTER):
        row.status, row.error, row.done_at = AdForwardStatus.FAILED, "no result from the worker", now
        row.save(update_fields=["status", "error", "done_at"])
    if AdForward.objects.filter(status__in=[AdForwardStatus.CLAIMED, AdForwardStatus.SENT], done_at__gt=now - CLAIM_GAP).exists():
        return None
    if AdForward.objects.filter(status=AdForwardStatus.CLAIMED).exists():
        return None
    row = (
        AdForward.objects.filter(status=AdForwardStatus.PENDING, due_at__lte=now, due_at__gte=now - timedelta(hours=6), group__ad_allowed=True, group__ad_status="active")
        .select_related("group", "channel")
        .order_by("due_at")
        .first()
    )
    if row is None:
        return None
    row.status, row.claimed_at = AdForwardStatus.CLAIMED, now
    row.save(update_fields=["status", "claimed_at"])
    return row
