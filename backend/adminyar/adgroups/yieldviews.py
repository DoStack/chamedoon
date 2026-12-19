"""Views of the forwarded channel post before and after every ad forward, and the yield per group built from them.

A forward copies the channel post into a group and the copy shows the post's own counter. So what we can honestly read is that counter:
  before = the post's views right before the forward (the account reads it just before it forwards),
  then 1 h, 6 h, 24 h and 72 h later (the account that forwarded reads it again, one stage per poll).
Gain of a stage = its views minus `before`. That gain also holds the channel's own subscribers still opening the post, and views from
any other forward of the same post. Two guards: the planner keeps forwards of one channel GAP_CHANNEL apart, and when another forward of
the same post fell inside the stage, the gain is shared between them (`shared`). Telegram gives no per-group view count for forwards.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.utils import timezone

from adminyar.models import AdForward, AdForwardStatus, AdForwardView, TargetGroup

STAGES = {"1h": timedelta(hours=1), "6h": timedelta(hours=6), "24h": timedelta(hours=24), "72h": timedelta(hours=72)}
LATE = {"1h": timedelta(hours=3), "6h": timedelta(hours=8), "24h": timedelta(hours=12), "72h": timedelta(hours=24)}  # a stage later than this is skipped
ORDER = ("before", "1h", "6h", "24h", "72h")
NOW = "now"  # the post's views today: read again once a day for 7 days, then once a week until 30 days (overwritten each time)
NOW_DAILY, NOW_UNTIL = timedelta(days=7), timedelta(days=30)
BEST = ("24h", "6h", "1h")  # the stage a group's yield is read at: 24 h, else the latest earlier one


def next_task(account: str, now: datetime | None = None) -> dict | None:
    """The oldest stage of a sent forward of this account that is due and not read yet."""
    now = now or timezone.now()
    rows = list(AdForward.objects.filter(status=AdForwardStatus.SENT, account=account, done_at__gte=now - NOW_UNTIL)
                .select_related("channel").prefetch_related("view_stages").order_by("done_at"))
    for row in rows:
        ids = [int(i) for i in (row.message_ids or []) if i]
        if not ids or not row.channel.username:
            continue
        have = {v.stage for v in row.view_stages.all()}
        for stage, wait in STAGES.items():
            due = row.done_at + wait
            if stage not in have and due <= now <= due + LATE[stage]:
                return {"id": row.pk, "stage": stage, "channel": {"username": row.channel.username, "tg_id": row.channel.chat_id}, "message_id": ids[0]}
    for row in rows:  # fixed stages first, then the "now" refresh
        ids = [int(i) for i in (row.message_ids or []) if i]
        if ids and row.channel.username and now_due(row, now):
            return {"id": row.pk, "stage": NOW, "channel": {"username": row.channel.username, "tg_id": row.channel.chat_id}, "message_id": ids[0]}
    return None


def now_due(row: AdForward, now: datetime) -> bool:
    age = now - row.done_at
    if age < timedelta(hours=24) or age > NOW_UNTIL:  # the fixed stages cover the first day
        return False
    last = next((v.taken_at for v in row.view_stages.all() if v.stage == NOW), None)
    if last is None:
        return True
    return now - last >= (timedelta(hours=24) if age <= NOW_DAILY else timedelta(days=7))


def record(row: AdForward, stage: str, *, views: int | None = None, forwards: int | None = None, error: str = "") -> AdForwardView | None:
    """One reading. The first reading of a stage stays (a repeat is ignored)."""
    if stage == NOW:
        obj = AdForwardView.objects.filter(ad_forward=row, stage=NOW).first()
        if obj is None:
            return AdForwardView.objects.create(ad_forward=row, stage=NOW, views=views, forwards=forwards, error=error[:60])
        if views is not None:  # a failed read keeps the last good number
            obj.views, obj.forwards = views, forwards
        obj.error, obj.taken_at = error[:60], timezone.now()
        obj.save(update_fields=["views", "forwards", "error", "taken_at"])
        return obj
    if stage not in ORDER:
        return None
    obj, _ = AdForwardView.objects.get_or_create(ad_forward=row, stage=stage, defaults={"views": views, "forwards": forwards, "error": error[:60]})
    return obj


def stages_of(row: AdForward) -> dict[str, int | None]:
    return {v.stage: v.views for v in row.view_stages.all()}


def gain(stages: dict[str, int | None], stage: str, fallback_before: int | None = None) -> int | None:
    before = stages.get("before", fallback_before)
    now = stages.get(stage)
    if before is None or now is None:
        return None
    return max(now - before, 0)


def _post_key(row: AdForward) -> tuple:
    return (row.channel_id, (row.message_ids or [None])[0])


@dataclass
class Yield:
    group: TargetGroup
    n: int = 0  # forwards with a before and a stage reading
    avg_7: float | None = None
    avg_30: float | None = None
    last_stage: str = ""
    shared: int = 0  # forwards whose gain was shared with another forward of the same post
    gains: list = field(default_factory=list)

    @property
    def trend(self) -> str:
        if self.avg_7 is None or self.avg_30 is None or self.avg_30 == 0:
            return ""
        ratio = self.avg_7 / self.avg_30
        return "up" if ratio >= 1.15 else "down" if ratio <= 0.85 else "flat"


def forward_gain(row: AdForward, others: list[AdForward]) -> tuple[float | None, str, bool]:
    """(views gained per forward, the stage it was read at, shared). Shared: another forward of the same post fell inside the stage."""
    st = stages_of(row)
    fallback = row.forward.views_start if row.forward_id else None
    for stage in BEST:
        g = gain(st, stage, fallback)
        if g is not None:
            end = row.done_at + STAGES[stage]
            n = 1 + sum(1 for o in others if o.pk != row.pk and _post_key(o) == _post_key(row) and row.done_at < o.done_at <= end)
            return g / n, stage, n > 1
    return None, "", False


def group_yield(now: datetime | None = None, days: int = 30) -> dict[int, Yield]:
    """group id -> yield per forward over the last 7 and 30 days, from forwards that have a before and at least a 1 h reading. Read only."""
    now = now or timezone.now()
    since = now - timedelta(days=days)
    sent = list(AdForward.objects.filter(status=AdForwardStatus.SENT, done_at__gte=since - timedelta(days=4)).select_related("forward", "group").prefetch_related("view_stages"))
    out: dict[int, Yield] = {}
    for row in sent:
        if row.done_at < since:
            continue
        y = out.setdefault(row.group_id, Yield(group=row.group))
        value, stage, shared = forward_gain(row, sent)
        if value is None:
            continue
        y.n += 1
        y.shared += int(shared)
        y.last_stage = stage
        y.gains.append((row.done_at, value))
    for y in out.values():
        week = [v for at, v in y.gains if at >= now - timedelta(days=7)]
        allv = [v for _, v in y.gains]
        y.avg_7 = sum(week) / len(week) if week else None
        y.avg_30 = sum(allv) / len(allv) if allv else None
    return out
