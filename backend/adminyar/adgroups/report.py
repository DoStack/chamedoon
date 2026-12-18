"""Numbers of the ad lane for Pulse, admin and the daily report. Read only: nothing here writes (Pulse's DB role cannot)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.utils import timezone

from adminyar import forwards
from adminyar.adgroups import winner
from adminyar.models import AdForward, AdForwardStatus, AdLaneState, ForwardLog, TargetGroup


@dataclass
class GroupRow:
    group: TargetGroup
    forwards: int = 0
    stayed: int = 0
    checked: int = 0
    views: float = 0.0
    joins: float = 0.0
    starts: float = 0.0
    opens: float = 0.0
    last_kind: str = ""
    last_at: datetime | None = None
    next_due: datetime | None = None
    primary: str = ""
    backups: list[str] | None = None

    @property
    def stayed_pct(self) -> int | None:
        return round(100 * self.stayed / self.checked) if self.checked else None


def state_or_default() -> AdLaneState:
    """Pulse reads only: no get_or_create."""
    return AdLaneState.objects.filter(pk=1).first() or AdLaneState()


def group_rows(now: datetime | None = None, days: int = 30) -> list[GroupRow]:
    now = now or timezone.now()
    since = now - timedelta(days=days)
    groups = {g.pk: GroupRow(group=g) for g in TargetGroup.objects.filter(ad_allowed=True).select_related("channel")}
    cache: dict = {}
    for row in ForwardLog.objects.filter(source="ad", posted_at__gte=since, group_id__in=list(groups)).select_related("group__channel", "channel").order_by("posted_at"):
        out = groups[row.group_id]
        out.forwards += 1
        if row.alive is not None:
            out.checked += 1
            out.stayed += int(row.alive)
        out.last_kind, out.last_at = row.kind, row.posted_at
        if winner.finished(row, now) and row.alive is not False:
            est = forwards.forward_estimate(row, cache=cache)
            out.views += winner.extra_views(row)
            out.joins += est["joins"]
            out.starts += est["starts"]
            out.opens += est["opens"]
    for plan in AdForward.objects.filter(status=AdForwardStatus.PENDING, group_id__in=list(groups)).order_by("due_at"):
        groups[plan.group_id].next_due = groups[plan.group_id].next_due or plan.due_at
    from adminyar.adgroups import plan as pl

    state = state_or_default()
    today = {r.group_id: r for r in AdForward.objects.filter(group_id__in=list(groups), day__gte=(now - timedelta(days=1)).date()).order_by("day", "id")}
    for pk, out in groups.items():
        planned = today.get(pk)
        out.primary = (planned.account if planned else "") or out.group.ad_account or state.account
        out.backups = pl.backups_of(out.group, state, now, out.primary)  # read only: state is never saved here
    return sorted(groups.values(), key=lambda r: (r.group.ad_status != "active", r.group.channel.username if r.group.channel_id else "", r.group.label))


@dataclass
class Missed:
    group: TargetGroup
    day: object
    reason: str


def _why_missing(group: TargetGroup, day, state: AdLaneState, now: datetime) -> str:
    from adminyar.adgroups import plan

    row = AdForward.objects.filter(group=group, day=day).first()
    if row is not None:
        if row.status == AdForwardStatus.SENT:
            return ""
        tail = (row.tries or [{}])[-1].get("error") if row.tries else ""
        if row.status == AdForwardStatus.PENDING:
            return f"waiting, not sent ({row.account}, due {row.due_at:%H:%M} UTC)"
        if row.status == AdForwardStatus.CLAIMED:
            return "sent to the worker, no result"
        return (row.error or tail or row.status)[:120]
    _account, why = plan.pick_account(group, state, now)
    if why:
        return why[:120]
    if not plan.available(group.channel, now):
        return "no post available in the channel"
    return "not planned"


def missed_today(now: datetime | None = None) -> list[Missed]:
    """Groups without a sent forward on their last closed local day: today once the group's clock passed 20:00, else yesterday (only when
    a forward was planned or the group stopped that day). Read only."""
    from adminyar.adgroups import plan

    now = now or timezone.now()
    state = state_or_default()
    out: list[Missed] = []
    for group in TargetGroup.objects.filter(ad_allowed=True).select_related("channel").order_by("pk"):
        local, today, _start, end = plan.day_window(group, now)
        day = today if local >= end else today - timedelta(days=1)
        if AdForward.objects.filter(group=group, day=day, status=AdForwardStatus.SENT).exists():
            continue
        if group.ad_status != "active":
            stopped = group.ad_stopped_at.astimezone(plan.group_tz(group)).date() if group.ad_stopped_at else None
            if stopped != day:
                continue  # stopped on an earlier day: it has its own status, not a daily miss
            out.append(Missed(group, day, f"stopped: {group.ad_stop_reason}"[:120]))
            continue
        if day != today and not AdForward.objects.filter(group=group, day=day).exists():
            continue  # yesterday and never planned: the lane was not running for it
        out.append(Missed(group, day, _why_missing(group, day, state, now)))
    return out


def kind_rows(now: datetime | None = None, days: int = 60) -> dict[str, list[winner.KindRow]]:
    """scope -> kinds, best first, from finished forwards only."""
    now = now or timezone.now()
    data = winner.collect(now - timedelta(days=days), now)
    return {sc: sorted(kinds.values(), key=lambda k: -k.per_forward) for sc, kinds in sorted(data.items())}


def decision_text(state: AdLaneState | None = None) -> str:
    state = state or state_or_default()
    if state.retest_until and state.retest_until > timezone.now():
        return f"{winner.UNKNOWN} (re-test until {state.retest_until:%Y-%m-%d})"
    if state.winner:
        return ", ".join(f"{k}: {v}" for k, v in state.winner.items())
    return winner.UNKNOWN


def lane_status(state: AdLaneState | None = None, now: datetime | None = None) -> str:
    state = state or state_or_default()
    now = now or timezone.now()
    if not state.enabled:
        return "off"
    if state.paused_until and state.paused_until > now:
        return f"paused until {state.paused_until:%Y-%m-%d %H:%M}: {state.stop_reason}"
    if state.account_stop_until and state.account_stop_until > now:
        return f"account stopped until {state.account_stop_until:%Y-%m-%d %H:%M}: {state.stop_reason}"
    return "on"


def daily_line(now: datetime | None = None) -> str:
    """One Persian line for the outreach daily report and the hub standup."""
    now = now or timezone.now()
    state = state_or_default()
    if not state.enabled:
        return ""
    since = now - timedelta(hours=24)
    sent = AdForward.objects.filter(status=AdForwardStatus.SENT, done_at__gte=since).count()
    failed = AdForward.objects.filter(status=AdForwardStatus.FAILED, done_at__gte=since).count()
    stopped = TargetGroup.objects.filter(ad_allowed=True).exclude(ad_status="active").count()
    total = TargetGroup.objects.filter(ad_allowed=True).count()
    status = lane_status(state, now)
    line = (f"گروه‌های تبلیغ: {sent} فوروارد در ۲۴ ساعت، {failed} ناموفق، {stopped} از {total} گروه متوقف؛ "
            f"وضعیت: {status}؛ برنده: {decision_text(state)}")
    missed = missed_today(now)
    if missed:  # every active group should get one a day: the ones that did not, with the reason (Mohammad 2026-12-18)
        shown = "، ".join(f"{m.group.username or m.group.label}: {m.reason}" for m in missed[:8])
        line += f"؛ امروز نرسید ({len(missed)}): {shown}"
    return line
