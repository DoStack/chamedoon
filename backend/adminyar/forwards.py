"""Forwards of our channel posts into outside groups: only the forward itself, no extra message in the group.

    admin forwards a channel post into a group, then pastes the forwarded message's link into adminyar -> ForwardLog
    tg_archive reads the forward (still there? which post?) and the post's views right away, at 24 h and at 48 h

What one forward tells us, and how sure it is:
- views: the copy in the group shows the channel post's own counter, so views gained = post views at 24 h minus at the
  forward. An estimate; two groups that got the same post at about the same time cannot be told apart.
- joins, bot starts, Mini App opens: Telegram does not say which group someone came from. We count the ones on the
  forwarded channel's city in the WINDOW after the forward, minus what that channel gets in a normal window without
  forwards (baseline). An estimate, and only fair when forwards of one channel are spread out in time (the bot warns).
- not measurable at all: who saw it, and which group a given person came from.
Plan: projects/chamedoon/exec/FORWARD-ATTRIBUTION-PROPOSAL-2026-12-01.md.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.db.models import Max, Q
from django.utils import timezone

from adminyar.models import AdminUser, ChannelAdminEvent, ChannelDayStats, ForwardLog, TargetGroup

WINDOW = timedelta(hours=24)  # results after a forward that count for it
SPACING = timedelta(hours=6)  # the bot asks to keep this much time between forwards of one channel
BASELINE_DAYS = 14
_PUBLIC_MSG = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/(?:s/)?([A-Za-z][A-Za-z0-9_]{3,31})/(\d{1,12})(?:[/?#].*)?$", re.IGNORECASE)
_PRIVATE_MSG = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/c/(\d{4,16})/(?:\d+/)?(\d{1,12})(?:[/?#].*)?$", re.IGNORECASE)
_GROUP = re.compile(r"^(?:@|(?:https?://)?(?:t\.me|telegram\.me)/)?([A-Za-z][A-Za-z0-9_]{3,31})/?$", re.IGNORECASE)
JOIN_KINDS = ("ParticipantJoin", "ParticipantJoinByRequest")  # not ParticipantJoinByInvite: an invite link has its own owner
# Links that are not a channel post: an admin's own link, outreach, the website, a share, a direct /start.
NOT_CHANNEL = re.compile(r"^(a-.*|o|site|share|direct|nosrc|bot|alert)$")


# --- parsing what the admin pastes -----------------------------------------------
@dataclass
class MessageRef:
    username: str = ""
    chat_id: int | None = None
    message_id: int = 0


def parse_message_link(text: str) -> MessageRef | None:
    """t.me/<group>/<id> or t.me/c/<internal id>/<id> (also with a topic id in between)."""
    text = (text or "").strip()
    if m := _PRIVATE_MSG.match(text):
        return MessageRef(chat_id=int(m.group(1)), message_id=int(m.group(2)))
    if m := _PUBLIC_MSG.match(text):
        return MessageRef(username=m.group(1), message_id=int(m.group(2)))
    return None


def parse_group(text: str) -> MessageRef | None:
    """@group, t.me/group, or a message link of the group."""
    ref = parse_message_link(text)
    if ref:
        return ref
    m = _GROUP.match((text or "").strip())
    if m and m.group(1).lower() not in {"joinchat", "addlist", "share", "c", "s"}:
        return MessageRef(username=m.group(1))
    return None


def find_group(ref: MessageRef) -> TargetGroup | None:
    if ref.username:
        return TargetGroup.objects.filter(username__iexact=ref.username).first()
    if ref.chat_id:
        return TargetGroup.objects.filter(chat_id=ref.chat_id).first()
    return None


def create_group(ref: MessageRef, channel, admin: AdminUser | None, title: str = "") -> TargetGroup:
    return find_group(ref) or TargetGroup.objects.create(username=ref.username, chat_id=ref.chat_id, title=title[:128], channel=channel, created_by=admin)


def record_forward(group: TargetGroup, message_id: int, admin: AdminUser | None, *, source: str = "human", account: str = "", posted_at=None, channel=None, channel_message_id=None) -> tuple[ForwardLog, bool]:
    """(row, created). The same group message twice is one forward. The channel is the group's until tg_archive reads the post."""
    return ForwardLog.objects.get_or_create(
        group=group,
        group_message_id=message_id,
        defaults={
            "admin_user": admin,
            "source": source,
            "account": account or (admin.team_account if admin else ""),
            "posted_at": posted_at or timezone.now(),
            "channel": channel or group.channel,
            "channel_message_id": channel_message_id,
        },
    )


def record_scanned(*, username: str, chat_id: int | None, title: str, message_id: int, posted_at, channel, channel_post: int | None) -> bool:
    """A forward of our channel post found in a group the reader account is already in. True when it is new.
    The group row is made on the first forward found there; the same message twice is one forward."""
    group = (TargetGroup.objects.filter(username__iexact=username).first() if username else None) or (TargetGroup.objects.filter(chat_id=chat_id).first() if chat_id else None)
    if group is None:
        group = TargetGroup.objects.create(username=username, chat_id=chat_id, title=title[:128], channel=channel)
    _, created = record_forward(group, message_id, None, source="agent", account="scan", posted_at=posted_at, channel=channel, channel_message_id=channel_post)
    return created


def recent_forward(channel, now: datetime | None = None) -> ForwardLog | None:
    """The newest forward of this channel's posts inside SPACING, if any: a new one now would blur both estimates."""
    now = now or timezone.now()
    return ForwardLog.objects.filter(channel=channel, posted_at__gte=now - SPACING).select_related("group").order_by("-posted_at").first()


def recent_groups(limit: int = 8) -> list[TargetGroup]:
    """Groups with the newest forwards first, then the newest added."""
    used = list(TargetGroup.objects.annotate(last=Max("forwards__posted_at")).filter(last__isnull=False).order_by("-last")[:limit])
    seen, out = set(), []
    for group in used + list(TargetGroup.objects.order_by("-created_at")[:limit]):
        if group.pk not in seen:
            seen.add(group.pk)
            out.append(group)
    return out[:limit]


def due_checks(now: datetime | None = None) -> list[ForwardLog]:
    """Forwards to read now: new ones (post and start views unknown), and those past 24 h or 48 h without that number."""
    now = now or timezone.now()
    q = Q(checked_at__isnull=True) | Q(views_24h__isnull=True, posted_at__lte=now - timedelta(hours=24)) | Q(views_48h__isnull=True, posted_at__lte=now - timedelta(hours=48))
    return list(ForwardLog.objects.filter(q, posted_at__gte=now - timedelta(days=4)).select_related("group", "admin_user").order_by("posted_at")[:40])


# --- what happened on a channel in a time range --------------------------------------
def _city(channel) -> str:
    from home.deeplink import slug

    return slug(channel.city) if channel.city else ""


def channel_results(channel, since: datetime, until: datetime) -> dict[str, int]:
    """Joins of the channel (admin log, not through an invite link), and housing-bot starts and Mini App opens that came from a
    channel post of its city (or its country, for a country channel), in [since, until)."""
    from home.deeplink import source_tag
    from home.models import HomeEntry
    from users.models import BotKind, BotStart

    joins = ChannelAdminEvent.objects.filter(channel=channel, kind__in=JOIN_KINDS, date__gte=since, date__lt=until).values("telegram_user_id").distinct().count()
    tag, city = source_tag(channel.country, channel.city), _city(channel)
    starts = set()
    for tid, payload, source in BotStart.objects.filter(bot=BotKind.HOUSING, started_at__gte=since, started_at__lt=until).values_list("telegram_user_id", "payload", "source"):
        lower = (payload or "").lower()
        if source == tag or (not NOT_CHANNEL.match(source or "") and (city and f"_{city}" in lower or (not city and f"_{channel.country.lower()}" in lower))):
            starts.add(tid)
    opens = set()
    for tid, source, entry_city in HomeEntry.objects.filter(created_at__gte=since, created_at__lt=until).exclude(telegram_user_id__isnull=True).values_list("telegram_user_id", "source", "city"):
        if source == tag or (not NOT_CHANNEL.match(source or "") and city and entry_city == city):
            opens.add(tid)
    return {"joins": joins, "starts": len(starts), "opens": len(opens)}


def baseline(channel, until: datetime) -> dict[str, float]:
    """What the channel gets in one WINDOW without any forward: the average over the last BASELINE_DAYS days, using only
    hours with no forward of this channel in the WINDOW before them. Zeros when there is no such history yet."""
    since = until - timedelta(days=BASELINE_DAYS)
    busy = list(ForwardLog.objects.filter(channel=channel, posted_at__gte=since - WINDOW, posted_at__lt=until).values_list("posted_at", flat=True))
    total = {"joins": 0, "starts": 0, "opens": 0}
    quiet_days = 0
    day = since
    while day + WINDOW <= until:
        if not any(day - WINDOW < p < day + WINDOW for p in busy):
            got = channel_results(channel, day, day + WINDOW)
            for k in total:
                total[k] += got[k]
            quiet_days += 1
        day += WINDOW
    return {k: (v / quiet_days if quiet_days else 0.0) for k, v in total.items()} | {"days": quiet_days}


# --- numbers per group -------------------------------------------------------------------
@dataclass
class GroupStats:
    group: TargetGroup
    forwards: int = 0
    alive: int = 0
    gone: int = 0
    views: int | None = None  # post views 24 h after minus at the forward, summed
    joins: float = 0.0  # window results minus baseline, shared among overlapping forwards
    starts: float = 0.0
    opens: float = 0.0
    shared: int = 0  # forwards whose window overlapped another forward of the same channel
    pending: int = 0  # forwards whose window is not over yet
    last: datetime | None = None  # newest forward in the range
    notes: list = field(default_factory=list)


def forward_estimate(row: ForwardLog, *, cache: dict | None = None) -> dict:
    """Results in this forward's WINDOW minus the channel's baseline, divided by the forwards of that channel whose windows
    overlap it. Keys joins/starts/opens (floats, never below 0), shared (bool), done (window over)."""
    cache = cache if cache is not None else {}
    channel = row.channel or row.group.channel
    end = row.posted_at + WINDOW
    overlap = ForwardLog.objects.filter(channel=channel, posted_at__gt=row.posted_at - WINDOW, posted_at__lt=end).count()
    got = channel_results(channel, row.posted_at, end)
    key = (channel.pk, row.posted_at.date())
    if key not in cache:
        cache[key] = baseline(channel, row.posted_at)
    base = cache[key]
    out = {k: max(0.0, got[k] - base[k]) / max(1, overlap) for k in ("joins", "starts", "opens")}
    return out | {"shared": overlap > 1, "done": end <= timezone.now(), "raw": got}


def group_stats(since: datetime, until: datetime, **filters) -> list[GroupStats]:
    """Per group over [since, until). `filters` narrow the forwards (ORM lookups on ForwardLog, e.g. admin_user_id=3)."""
    out: dict[int, GroupStats] = {}
    cache: dict = {}
    for row in ForwardLog.objects.filter(posted_at__gte=since, posted_at__lt=until, **filters).select_related("group__channel", "channel"):
        s = out.setdefault(row.group_id, GroupStats(group=row.group))
        s.forwards += 1
        s.last = max(s.last, row.posted_at) if s.last else row.posted_at
        if row.alive is True:
            s.alive += 1
        elif row.alive is False:
            s.gone += 1
        if row.views_24h is not None and row.views_start is not None:
            s.views = (s.views or 0) + max(0, row.views_24h - row.views_start)
        est = forward_estimate(row, cache=cache)
        s.joins += est["joins"]
        s.starts += est["starts"]
        s.opens += est["opens"]
        s.shared += int(est["shared"])
        s.pending += int(not est["done"])
    return sorted(out.values(), key=lambda s: (-s.joins, -s.starts, -(s.views or 0), -s.forwards, s.group.label))


def channel_totals(since: datetime, until: datetime) -> dict[str, int]:
    """Telegram's own numbers over all our channels: views and new followers that came from groups (exact, but not per group)."""
    total = {"views_groups": 0, "views_all": 0, "followers_groups": 0, "days": 0}
    days = set()
    for row in ChannelDayStats.objects.filter(day__gte=since.date(), day__lt=until.date()):
        days.add(row.day)
        total["views_groups"] += int((row.views_by_source or {}).get("Groups") or 0)
        total["views_all"] += sum(int(v or 0) for v in (row.views_by_source or {}).values())
        total["followers_groups"] += int((row.new_followers_by_source or {}).get("Groups") or 0)
    total["days"] = len(days)
    return total
