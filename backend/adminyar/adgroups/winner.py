"""Yield per post kind and the winner rule of the ad lane.

Yield of one forward = extra views + joins + bot starts + Mini App opens in the 24 h after it (the estimates of
adminyar.forwards, minus the channel's normal rate), minus DELETE_PENALTY when the group deleted the forward.
Winner rule (brief 2026-12-17): once every kind that was forwarded in a country has at least MIN_FORWARDS forwards there
and at least MIN_DAYS days passed since the first one, the kind with the best mean yield is the only one sent, per country
when every country has enough data, else overall. If the winner's mean yield over the last 14 days is 30 % under what it had
when chosen, every kind rotates again for 7 days and the winner is decided anew from those 7 days.
Until then the answer is «هنوز معلوم نیست».
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone as dt_timezone

from django.utils import timezone

from adminyar import forwards
from adminyar.models import AdLaneState, ForwardLog, PostViewSnapshot

MIN_FORWARDS = 3
MIN_DAYS = 7
DELETE_PENALTY = 10.0  # one deleted forward counts like losing this many extra views or joins
DROP = 0.30
DROP_DAYS = 14
RETEST_DAYS = 7
UNKNOWN = "هنوز معلوم نیست"


@dataclass
class KindRow:
    kind: str
    forwards: int = 0
    stayed: int = 0
    gone: int = 0
    views: float = 0.0
    joins: float = 0.0
    starts: float = 0.0
    opens: float = 0.0

    @property
    def total(self) -> float:
        return self.views + self.joins + self.starts + self.opens - DELETE_PENALTY * self.gone

    @property
    def per_forward(self) -> float:
        return self.total / self.forwards if self.forwards else 0.0


def extra_views(row: ForwardLog) -> float:
    """Post views gained in 24 h after the forward, minus what the post gained in the 24 h before it (its normal rate).
    No snapshot before the forward: the raw gain, and the pulse page says so."""
    if row.views_24h is None or row.views_start is None:
        return 0.0
    gain = max(0, row.views_24h - row.views_start)
    if row.channel_id and row.channel_message_id:
        before = (
            PostViewSnapshot.objects.filter(channel=row.channel, message_id=row.channel_message_id, at__lte=row.posted_at - timedelta(hours=18), at__gte=row.posted_at - timedelta(hours=30))
            .order_by("-at")
            .first()
        )
        if before:
            gain = max(0, gain - max(0, row.views_start - before.views))
    return float(gain)


def finished(row: ForwardLog, now: datetime) -> bool:
    """The 24 h window is over and the outcome is known (alive with its 24 h views, or deleted)."""
    return now - row.posted_at >= forwards.WINDOW and (row.views_24h is not None or row.alive is False)


def collect(since: datetime, now: datetime | None = None) -> dict[str, dict[str, KindRow]]:
    """scope (country code) -> kind -> KindRow, over the finished lane forwards since `since`."""
    now = now or timezone.now()
    out: dict[str, dict[str, KindRow]] = defaultdict(dict)
    cache: dict = {}
    for row in ForwardLog.objects.filter(source="ad", posted_at__gte=since).exclude(kind="").select_related("group__channel", "channel"):
        if not finished(row, now):
            continue
        scope = ((row.channel or row.group.channel).country or "ALL").upper()
        bucket = out[scope].setdefault(row.kind, KindRow(kind=row.kind))
        bucket.forwards += 1
        if row.alive is False:
            bucket.gone += 1
            continue
        bucket.stayed += 1
        est = forwards.forward_estimate(row, cache=cache)
        bucket.views += extra_views(row)
        bucket.joins += est["joins"]
        bucket.starts += est["starts"]
        bucket.opens += est["opens"]
    return out


def ready(kinds: dict[str, KindRow], first: datetime | None, now: datetime) -> bool:
    return bool(kinds) and all(k.forwards >= MIN_FORWARDS for k in kinds.values()) and first is not None and now - first >= timedelta(days=MIN_DAYS)


def best(kinds: dict[str, KindRow]) -> KindRow:
    return max(kinds.values(), key=lambda k: (round(k.per_forward, 6), -k.gone, k.forwards))


def pooled(data: dict[str, dict[str, KindRow]]) -> dict[str, KindRow]:
    out: dict[str, KindRow] = {}
    for kinds in data.values():
        for kind, row in kinds.items():
            t = out.setdefault(kind, KindRow(kind=kind))
            t.forwards += row.forwards
            t.stayed += row.stayed
            t.gone += row.gone
            t.views += row.views
            t.joins += row.joins
            t.starts += row.starts
            t.opens += row.opens
    return out


def first_forward(since: datetime) -> datetime | None:
    row = ForwardLog.objects.filter(source="ad", posted_at__gte=since).exclude(kind="").order_by("posted_at").first()
    return row.posted_at if row else None


def data_start(state: AdLaneState) -> datetime:
    """Whole history, or only the re-test week after a yield drop."""
    if state.retest_until:
        return state.retest_until - timedelta(days=RETEST_DAYS)
    return datetime(2026, 12, 1, tzinfo=dt_timezone.utc)


def decide(now: datetime | None = None) -> str:
    """Run daily. Sets the winner when the rule says so, starts a re-test when the winner's yield dropped. Returns a short note."""
    now = now or timezone.now()
    state = AdLaneState.load()
    if not state.enabled:
        return ""
    if state.retest_until and state.retest_until > now:
        return "re-test running"
    if state.winner:
        return check_drop(state, now)
    since = data_start(state)
    first = first_forward(since)
    data = collect(since, now)
    scopes = {sc: kinds for sc, kinds in data.items() if kinds}
    won: dict[str, str] = {}
    yields: dict[str, float] = {}
    if scopes and all(ready(kinds, first_forward_scope(sc, since), now) for sc, kinds in scopes.items()) and len(scopes) >= 2:
        for sc, kinds in scopes.items():
            row = best(kinds)
            won[sc], yields[sc] = row.kind, row.per_forward
    else:
        total = pooled(data)
        if ready(total, first, now):
            row = best(total)
            won["ALL"], yields["ALL"] = row.kind, row.per_forward
    if not won:
        return UNKNOWN
    state.winner, state.winner_yield, state.decided_at = won, yields, now
    state.save(update_fields=["winner", "winner_yield", "decided_at"])
    return "winner " + ", ".join(f"{k}={v}" for k, v in won.items())


def first_forward_scope(scope: str, since: datetime) -> datetime | None:
    rows = ForwardLog.objects.filter(source="ad", posted_at__gte=since).exclude(kind="").select_related("group__channel", "channel").order_by("posted_at")
    for row in rows:
        if ((row.channel or row.group.channel).country or "ALL").upper() == scope:
            return row.posted_at
    return None


def check_drop(state: AdLaneState, now: datetime) -> str:
    """The winner's mean yield over the last DROP_DAYS days against its yield when chosen."""
    if not state.decided_at or now - state.decided_at < timedelta(days=DROP_DAYS):
        return "winner holds"
    recent = collect(now - timedelta(days=DROP_DAYS), now)
    for sc, kind in state.winner.items():
        before = float((state.winner_yield or {}).get(sc) or 0)
        kinds = pooled(recent) if sc == "ALL" else recent.get(sc, {})
        row = kinds.get(kind)
        if row and row.forwards >= MIN_FORWARDS and before > 0 and row.per_forward < before * (1 - DROP):
            state.winner, state.winner_yield, state.decided_at = {}, {}, None
            state.retest_until = now + timedelta(days=RETEST_DAYS)
            state.save(update_fields=["winner", "winner_yield", "decided_at", "retest_until"])
            return f"re-test: {kind} in {sc} fell from {before:.1f} to {row.per_forward:.1f} per forward"
    return "winner holds"
