"""Promo page: forwards into outside groups, what each human admin did, and how our channel posts do.

Numbers come from adminyar (PR #368): `adminyar.forwards.group_stats` for the per-group estimates (same code as the
owners' /groups card), `adminyar.attribution.stats` for each admin's day (same as the admins' table), and the tg_archive
copies of Telegram data (PostViewSnapshot, ChannelDayStats). Read only, through the pulse_ro role.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from django.core.cache import cache
from django.db.models import Count, Max

from adminyar import attribution, forwards
from adminyar.models import AdminRole, AdminUser, AuditLog, ChannelDayStats, ForwardLog, PostViewSnapshot
from adminyar.posts import J_MONTHS, place
from home.models import HomeChannel
from outreach.models import OutreachMessage, OutreachStatus, SentBy

FAKE_SPONSOR_MEMBERS = 2000  # per channel, bought on 2026-11-08 (baseline); Telegram counts them as members
TOP_POSTS = 6
FEED_SIZE = 40
SOURCES_FA = {
    "Followers": "اعضا", "Groups": "گروه‌ها", "Channels": "کانال‌ها", "Search": "جستجو", "Private chats": "پی‌وی",
    "PM": "پی‌وی", "Other": "سایر", "URL": "لینک", "Invite links": "لینک دعوت", "Similar channels": "کانال‌های مشابه",
}


def shamsi(dt) -> str:
    import jdatetime

    j = jdatetime.date.fromgregorian(date=dt.date())
    return f"{j.day} {J_MONTHS[j.month - 1]}"


def channels() -> list[HomeChannel]:
    return list(HomeChannel.objects.filter(enabled=True).order_by("country", "city"))


def admins() -> list[AdminUser]:
    return list(AdminUser.objects.filter(active=True).order_by("role", "name"))


def _fw_filters(admin_id: int | None, channel_id: int | None) -> dict:
    out = {}
    if admin_id:
        out["admin_user_id"] = admin_id
    if channel_id:
        out["group__channel_id"] = channel_id
    return out


# --- 1. per group -----------------------------------------------------------------------
def group_table(since, until, admin_id=None, channel_id=None) -> list[dict]:
    """forwards.group_stats, cached 5 minutes (the estimates read bot starts and app opens for 14 days of baseline)."""
    key = f"pulse:promo:groups:{since:%Y%m%d%H%M}:{until:%Y%m%d%H}:{admin_id}:{channel_id}"
    found = cache.get(key)
    if found is not None:
        return found
    out = []
    for s in forwards.group_stats(since, until, **_fw_filters(admin_id, channel_id)):
        g = s.group
        out.append({
            "label": g.label, "link": f"https://t.me/{g.username}" if g.username else "", "place": place(g.channel),
            "forwards": s.forwards, "alive": s.alive, "gone": s.gone, "unknown": s.forwards - s.alive - s.gone,
            "views": s.views, "joins": round(s.joins, 1), "starts": round(s.starts, 1), "opens": round(s.opens, 1),
            "shared": s.shared, "pending": s.pending, "last": s.last,
        })
    cache.set(key, out, 300)
    return out


# --- 2. per admin -----------------------------------------------------------------------
def admin_table(since, until, admin_id=None) -> list[dict]:
    people = [a for a in admins() if (a.pk == admin_id if admin_id else a.role != AdminRole.OWNER or _did_something(a, since, until))]
    out = []
    for a in people:
        s = attribution.stats(a, since, until)
        mine = ForwardLog.objects.filter(posted_at__gte=since, posted_at__lt=until, admin_user=a)
        agent = ForwardLog.objects.none()
        human_msgs = OutreachMessage.objects.none()
        if a.team_account:
            agent = ForwardLog.objects.filter(posted_at__gte=since, posted_at__lt=until, source="agent", account=a.team_account)
            human_msgs = OutreachMessage.objects.filter(account__name=a.team_account, sent_by=SentBy.HUMAN)
        audit = AuditLog.objects.filter(admin_user=a, created_at__gte=since, created_at__lt=until)
        out.append({
            "id": a.pk, "name": a.name or str(a.telegram_user_id), "account": a.team_account, "owner": a.role == AdminRole.OWNER,
            "group_forwards": mine.exclude(source="agent").count(),
            "groups_used": mine.values("group_id").distinct().count(),
            "agent_forwards": agent.count(),
            "person_forwards": s.forwards,
            "done": s.messaged,
            "failed": human_msgs.filter(status=OutreachStatus.FAILED, updated_at__gte=since, updated_at__lt=until).count(),
            "pending": human_msgs.filter(status=OutreachStatus.SENDING).count(),
            "replied": s.replied,
            "agent_sent": s.agent_sent,
            "photos": audit.filter(action="photo_attach", result="ok").count(),
            "starts": s.starts, "joins": s.joins, "listings": s.listings,
            "last_seen": a.last_seen,
        })
    return out


def _did_something(admin: AdminUser, since, until) -> bool:
    return AuditLog.objects.filter(admin_user=admin, created_at__gte=since, created_at__lt=until).exists() or ForwardLog.objects.filter(
        admin_user=admin, posted_at__gte=since, posted_at__lt=until
    ).exists()


def forwards_by_day(day_list: list[str], since, until, tz, admin_id=None, channel_id=None) -> dict:
    """Stacked bars: group forwards per day, one series per admin (human) plus one per account for the agent."""
    per = defaultdict(lambda: defaultdict(int))
    qs = ForwardLog.objects.filter(posted_at__gte=since, posted_at__lt=until, **_fw_filters(admin_id, channel_id)).select_related("admin_user")
    for row in qs:
        who = f"ایجنت · {row.account}" if row.source == "agent" else (row.admin_user.name if row.admin_user else (row.account or "؟"))
        per[who][row.posted_at.astimezone(tz).date().isoformat()] += 1
    series = [{"name": who, "data": [days.get(d, 0) for d in day_list]} for who, days in sorted(per.items())]
    return {"type": "bars", "x": day_list, "stack": True, "series": series or [{"name": "فوروارد", "data": [0] * len(day_list)}]}


# --- 3. channel posts -------------------------------------------------------------------
def channel_sources(day_list: list[str], since, until, channel_id=None) -> tuple[dict, dict, dict]:
    """Telegram's own daily graphs (exact, per channel): views and new followers by source. Returns two charts and totals."""
    views = defaultdict(lambda: defaultdict(int))
    follows = defaultdict(lambda: defaultdict(int))
    joined = defaultdict(int)
    qs = ChannelDayStats.objects.filter(day__gte=day_list[0], day__lte=day_list[-1])
    if channel_id:
        qs = qs.filter(channel_id=channel_id)
    for row in qs:
        d = row.day.isoformat()
        for k, v in (row.views_by_source or {}).items():
            views[k][d] += int(v or 0)
        for k, v in (row.new_followers_by_source or {}).items():
            follows[k][d] += int(v or 0)
        joined[d] += int(row.joined or 0)

    def chart(data):
        keys = sorted(data, key=lambda k: -sum(data[k].values()))
        return {"type": "bars", "x": day_list, "stack": True,
                "series": [{"name": SOURCES_FA.get(k, k), "data": [data[k].get(d, 0) for d in day_list]} for k in keys] or [{"name": "—", "data": [0] * len(day_list)}]}

    in_range = [d for d in day_list if since.date().isoformat() <= d]
    totals = {
        "views": {SOURCES_FA.get(k, k): sum(v.get(d, 0) for d in in_range) for k, v in views.items()},
        "follows": {SOURCES_FA.get(k, k): sum(v.get(d, 0) for d in in_range) for k, v in follows.items()},
        "joined": sum(joined.get(d, 0) for d in in_range),
        "days": len({d for v in views.values() for d in v if d in in_range}),
    }
    return chart(views), chart(follows), totals


def default_post_channel(channel_id=None) -> int | None:
    if channel_id:
        return channel_id
    top = PostViewSnapshot.objects.values("channel_id").annotate(n=Count("id")).order_by("-n").first()
    return top["channel_id"] if top else None


def post_views(day_list: list[str], since, until, tz, channel_id) -> tuple[dict, list[dict]]:
    """Views per post over time (one line per post, last value of each day carried forward) and a table of the posts
    seen in the range. Snapshots are written only when the count changed, every 3 h, for posts up to 7 days old."""
    if not channel_id:
        return {"type": "line", "x": day_list, "series": []}, []
    channel = HomeChannel.objects.filter(pk=channel_id).first()
    snaps = PostViewSnapshot.objects.filter(channel_id=channel_id, at__lt=until).order_by("message_id", "at")
    posts = defaultdict(list)
    for s in snaps:
        posts[s.message_id].append(s)
    seen = {m: rows for m, rows in posts.items() if rows[-1].at >= since}
    table = []
    for m, rows in seen.items():
        first, last = rows[0], rows[-1]
        table.append({
            "id": m, "link": f"https://t.me/{channel.username}/{m}" if channel else "", "first": first.views, "first_at": first.at,
            "last": last.views, "last_at": last.at, "gain": last.views - first.views, "forwards": last.forwards, "snaps": len(rows),
        })
    table.sort(key=lambda r: -r["last"])
    series = []
    for r in table[:TOP_POSTS]:
        by_day = {}
        for s in posts[r["id"]]:
            by_day[s.at.astimezone(tz).date().isoformat()] = s.views
        data, cur = [], None
        first_day = posts[r["id"]][0].at.astimezone(tz).date().isoformat()
        for d in day_list:
            cur = by_day.get(d, cur)
            data.append(cur if d >= first_day else None)
        series.append({"name": f"#{r['id']}", "data": data})
    return {"type": "line", "x": day_list, "series": series}, table


# --- 4. feed ---------------------------------------------------------------------------
def feed(since, until, admin_id=None, channel_id=None) -> list[dict]:
    out = []
    qs = ForwardLog.objects.filter(posted_at__gte=since, posted_at__lt=until, **_fw_filters(admin_id, channel_id)).select_related("group", "admin_user", "channel")[:FEED_SIZE]
    for row in qs:
        ch = row.channel or row.group.channel
        v1h = None
        if row.channel_message_id and ch:
            snap = PostViewSnapshot.objects.filter(
                channel=ch, message_id=row.channel_message_id, at__gte=row.posted_at, at__lte=row.posted_at + timedelta(minutes=90)
            ).order_by("-at").first()
            v1h = snap.views if snap else None
        gain = lambda v: (v - row.views_start) if v is not None and row.views_start is not None else None  # noqa: E731
        out.append({
            "at": row.posted_at, "link": row.link, "group": row.group.label, "place": place(ch) if ch else "",
            "admin": row.admin_user.name if row.admin_user else "", "account": row.account, "source": row.source,
            "post": f"https://t.me/{ch.username}/{row.channel_message_id}" if ch and row.channel_message_id else "",
            "post_id": row.channel_message_id, "v0": row.views_start, "v1h": v1h, "v24": row.views_24h, "g1h": gain(v1h), "g24": gain(row.views_24h),
            "alive": row.alive, "note": row.check_note,
        })
    return out


def last_forward_at():
    return ForwardLog.objects.aggregate(m=Max("posted_at"))["m"]
