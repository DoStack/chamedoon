"""Weekly learning: which source, topic and post kind give posts that survive 48 h and bring opens.

Survival and opens are counted per group of posts in the last 28 days. The result becomes a weight per found_by
(`OutreachSettings.groups_source_weights`) that orders which found groups are tried first; one line goes to the daily note.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from home.models import HomeEntry
from outreach.models import GroupActionKind, GroupActionStatus, OutreachHealthEvent, OutreachSettings, OutreachGroupAction

EVERY = timedelta(days=7)
WINDOW = timedelta(days=28)
MIN_POSTS = 3
WEIGHT_RANGE = (0.6, 1.6)


def stats(now: datetime) -> dict[str, dict[str, dict[str, float]]]:
    """{dimension: {value: {posts, survived, opens}}} for posts that finished their 48 h checks."""
    out: dict[str, dict[str, dict[str, float]]] = {"source": defaultdict(lambda: defaultdict(float)), "topic": defaultdict(lambda: defaultdict(float)), "kind": defaultdict(lambda: defaultdict(float))}
    posts = OutreachGroupAction.objects.filter(
        kind__in=(GroupActionKind.POST, GroupActionKind.REPLY), status=GroupActionStatus.DONE, done_at__gte=now - WINDOW, done_at__lte=now - timedelta(hours=48)
    ).select_related("group")
    for post in posts:
        if post.group is None:
            continue
        last = OutreachGroupAction.objects.filter(parent=post, kind=GroupActionKind.CHECK).order_by("-stage").first()
        survived = bool(last and last.alive)
        opens = HomeEntry.objects.filter(start_param=post.start_param).count() if post.start_param else 0
        for dim, value in (("source", post.group.found_by or "keywords"), ("topic", post.group.topic or "?"), ("kind", post.post_kind or "?")):
            row = out[dim][value]
            row["posts"] += 1
            row["survived"] += survived
            row["opens"] += opens
    return out


def weight(row: dict[str, float]) -> float:
    """Survival share and opens per post, mapped into a range so one bad week never kills a source."""
    if row["posts"] < MIN_POSTS:
        return 1.0
    score = 0.7 * (row["survived"] / row["posts"]) + 0.3 * min(row["opens"] / row["posts"], 2) / 2
    low, high = WEIGHT_RANGE
    return round(low + (high - low) * score, 2)


def weekly(now: datetime) -> bool:
    settings = OutreachSettings.load()
    if settings.groups_learn_at and now - settings.groups_learn_at < EVERY:
        return False
    data = stats(now)
    weights = {value: weight(row) for value, row in data["source"].items()}
    settings.groups_source_weights = {**(settings.groups_source_weights or {}), **weights}
    settings.groups_learn_at = now
    settings.save(update_fields=["groups_source_weights", "groups_learn_at"])

    def best(dim: str) -> str:
        rows = {k: v for k, v in data[dim].items() if v["posts"] >= MIN_POSTS}
        if not rows:
            return "-"
        key = max(rows, key=lambda k: weight(rows[k]))
        return f"{key} ({int(rows[key]['survived'])}/{int(rows[key]['posts'])} survived, {int(rows[key]['opens'])} opens)"

    OutreachHealthEvent.objects.create(key="group_learn", detail=f"best source {best('source')}; best topic {best('topic')}; best post kind {best('kind')}")
    return True


def source_weight(found_by: str) -> float:
    return float((OutreachSettings.load().groups_source_weights or {}).get(found_by or "keywords", 1.0))
