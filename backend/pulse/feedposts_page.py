"""Pulse, automatic home posts (autopilot brief 2026-12-17): what the engine wrote, sent, stopped and why, and the A/B result
of the two texts. Read only. The list is bound-parameter SQL over `home_homefeedpost`; the A/B numbers come from the engine's
own `home.feedposts.stats` inside a read-only transaction, so Pulse and the engine can never disagree. Until both texts have
600 views and p < 0.05 the verdict is «هنوز معلوم نیست» and the page says how far each text is."""

from __future__ import annotations

from django.db import connection, transaction

from home.feedposts import stats
from home.models import FeedPostStatus, HomeFeedPost
from pulse.db import rows
from pulse.views import Window, _local, _render, staff_only

PAGE = 100
STATUSES = [value for value, _ in FeedPostStatus.choices]


def ab_numbers() -> dict:
    """The engine's A/B numbers over every sent post, read inside a read-only transaction."""
    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
        posts = list(HomeFeedPost.objects.filter(status=FeedPostStatus.SENT).select_related("channel"))
        by_version = stats.by_version(posts)
    verdict = stats.verdict(by_version)
    items = []
    for version in (1, 2):
        item = by_version[version]
        items.append(
            {
                "version": version,
                "posts": item.posts,
                "views": item.views,
                "opens": item.opens,
                "per100": item.per100,
                "first_opens": item.first_opens,
                "contacts": item.contacts,
                "forwards": item.forwards,
                "missing_views": max(0, stats.MIN_VIEWS - item.views),
                "enough": item.views >= stats.MIN_VIEWS,
            }
        )
    one, two = by_version[1], by_version[2]
    p = stats.p_value(one.opens, one.views, two.opens, two.views) if min(one.views, two.views) >= stats.MIN_VIEWS else None
    return {"items": items, "verdict": verdict, "known": verdict != stats.UNKNOWN, "p": None if p is None else round(p, 4)}


@staff_only
def home_posts(request):
    w = Window(request)
    status = request.GET.get("status", "")
    if status not in STATUSES:
        status = ""
    where, params = ["p.created_at >= %s and p.created_at < %s"], list(w.sql_bounds())
    if status:
        where.append("p.status = %s")
        params.append(status)
    base = "from home_homefeedpost p join home_homechannel c on c.id = p.channel_id where "
    counts = {r["status"]: r["n"] for r in rows("select p.status, count(*) n " + base + "p.created_at >= %s and p.created_at < %s group by 1", w.sql_bounds())}
    found = rows(
        "select p.id, p.kind, c.username channel, coalesce(p.version_override, p.version) version, p.status, p.error, p.created_at, p.send_after, p.sent_at, p.views "
        + base + " and ".join(where) + " order by p.created_at desc, p.id desc limit %s",
        [*params, PAGE],
    )
    for r in found:
        r["created"], r["due"], r["sent"] = _local(r["created_at"]), _local(r["send_after"]), _local(r["sent_at"])
    chips = [(key, label, counts.get(key, 0), f"?status={key}&r={w.key}", status == key) for key, label in FeedPostStatus.choices]
    return _render(request, "home_posts.html", "home_posts", "Home posts", rows=found, chips=chips, ab=ab_numbers(), min_views=stats.MIN_VIEWS, status=status, total=sum(counts.values()))
