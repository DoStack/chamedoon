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
    return sorted(groups.values(), key=lambda r: (r.group.ad_status != "active", r.group.channel.username if r.group.channel_id else "", r.group.label))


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
    return (f"گروه‌های تبلیغ: {sent} فوروارد در ۲۴ ساعت، {failed} ناموفق، {stopped} از {total} گروه متوقف؛ "
            f"وضعیت: {status}؛ برنده: {decision_text(state)}")
