"""Step 7: one line a day for the outreach daily report, and a weekly city coverage table."""

from __future__ import annotations

from datetime import datetime, timedelta

from home.models import HomeListing, PostStatus
from outreach.models import CandidateState, OutreachSettings, ScoutDaily, SourceCandidate
from outreach.scout import caps, cities, learn


def daily_line(at: datetime | None = None) -> str:
    """Yesterday-to-now numbers of the scout, in one Persian line. Empty while the scout was never switched on."""
    at = at or caps.now()
    row = OutreachSettings.load()
    day = ScoutDaily.objects.filter(day=caps.today(at)).first()
    if not row.scout_enabled and day is None:
        return ""
    state = caps.paused(row, at)
    head = "خاموش" if state == "switch_off" else (f"متوقف ({state.split(':', 1)[1]})" if state else "روشن")
    day = day or ScoutDaily(day=caps.today(at))
    active = SourceCandidate.objects.filter(state=CandidateState.ACTIVE).count()
    return (
        f"منبع‌یاب ({head}): پیدا شد {day.found}، قضاوت {day.judged}، قبول {day.passed}، آزمایش شروع {day.trials}، "
        f"نگه‌داشته {day.kept}، حذف {day.dropped}، عضویت {day.joins}؛ الان آزمایشی {caps.trials_now()}، فعال {active}"
    )


def weekly_table(at: datetime | None = None) -> str:
    """Per city: sources by state and accepted unique listings of the last 7 days. Printed on Sundays (Toronto)."""
    at = at or caps.now()
    coverage = learn.city_coverage(at)
    since = at - timedelta(days=7)
    lines = ["جدول هفتگی منبع‌یاب (شهر | فعال | آزمایشی | خاموش | آگهی یکتای هفته | پوشش%)"]
    for city in cities.CITIES:
        states = SourceCandidate.objects.filter(city=city)
        listings = HomeListing.objects.filter(post__status=PostStatus.ACCEPTED, canonical__isnull=True, post__posted_at__gte=since, city__in=cities.spellings(city)).count()
        pct = coverage.get(city)
        lines.append(
            f"{city} | {states.filter(state=CandidateState.ACTIVE).count()} | {states.filter(state=CandidateState.TRIAL).count()} | "
            f"{states.filter(state=CandidateState.OFF).count()} | {listings} | {'-' if pct is None else pct}"
        )
    return "\n".join(lines)
