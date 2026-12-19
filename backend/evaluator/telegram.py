"""The Monday message: short Persian, numbers from the scorecards."""

from __future__ import annotations

from evaluator import judge
from evaluator.models import Change, Scorecard
from evaluator.run import week_key

NAMES = {
    "dm": "DM",
    "adlane": "فوروارد گروه‌ها",
    "group_scout": "گروه‌یاب",
    "source_scout": "منبع‌یاب",
    "home_posts": "پست خانه",
    "crawl": "کرال",
    "instagram": "اینستاگرام",
    "host_health": "سلامت هاست",
}
LABELS = {
    "reply_rate": "نرخ پاسخ",
    "view_gain_24h": "رشد بازدید ۲۴س",
    "found_to_active_pct": "پیدا→فعال",
    "new_unique_listings": "آگهی یکتا",
    "avg_views": "میانگین بازدید",
    "listings_created": "آگهی جدید",
}
PAGE = "https://chamedoon.info/admin/pulse/console/evaluator/"


def _arrow(now, before) -> str:
    if now is None or before in (None, 0):
        return ""
    change = 100 * (now - before) / before
    return f" {'↑' if change > 0 else '↓'}{abs(change):.0f}٪" if abs(change) >= 1 else " ="


def text(week) -> str:
    lines = [f"گزارش هفتگی ارزیاب — هفته {week:%Y-%m-%d}"]
    for card in Scorecard.objects.filter(week_start=week).order_by("agent"):
        name = NAMES.get(card.agent, card.agent)
        if card.na:
            lines.append(f"• {name}: داده هنوز نیست")
            continue
        now, before = card.kpis.get(card.main_kpi), card.prior.get(card.main_kpi)
        lines.append(f"• {name}: {LABELS.get(card.main_kpi, card.main_kpi)} {now if now is not None else '—'}{_arrow(now, before)}")
    running = Change.objects.filter(status=Change.RUNNING).count()
    ended = Change.objects.filter(status__in=[Change.KEPT, Change.ROLLED_BACK], ended_at__gte=_since(week)).order_by("-id")[:4]
    for change in ended:
        lines.append(f"{'✅ نگه داشته شد' if change.status == Change.KEPT else '↩️ برگشت'}: {change.title[:80]}")
    for change in Change.objects.filter(week_start=week, status=Change.PROPOSAL_ONLY)[:3]:
        lines.append(f"💡 پیشنهاد (نیاز به تایید تو): {change.title[:90]}")
    if running:
        lines.append(f"آزمایش در جریان: {running}")
    lines.append(f"هزینه مدل: ${judge.spent(week):.2f} از ${judge.weekly_cap():.0f}")
    lines.append(PAGE)
    return "\n".join(lines)


def _since(week):
    from datetime import datetime, time, timedelta

    from evaluator.kpis import TZ

    return datetime.combine(week, time.min, tzinfo=TZ) - timedelta(days=1)


def send(now=None) -> str:
    from django.utils import timezone

    from outreach.notify import tell_mohammad

    body = text(week_key(now or timezone.now()))
    tell_mohammad(body)
    return body
