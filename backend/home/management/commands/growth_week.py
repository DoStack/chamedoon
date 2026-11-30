"""New and returning people per week, on the housing bot and the Mini App, and where they came from.

    python manage.py growth_week                 # the last 4 weeks (Mon-Sun, America/Toronto), team left out
    python manage.py growth_week --weeks 8 --team

Reads only: users.BotStart (bot=housing), home.HomeEntry, users.User, home.HomeUserPrefs. See home/entry.py for the
source tags.

- Bot users: people with a housing-bot /start that week. Mini App users: people with a Mini App open that week.
- New: the first time we ever saw the person (first /start, first Mini App open, or the user row of someone who was
  not imported from a market post) falls in that week. Everyone else active that week is returning.
- Source of a new person: the source of their first /start or first open, else their first link tag (first_src).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand
from django.utils import timezone

ZONE = ZoneInfo("America/Toronto")


def week_start(day) -> datetime:
    monday = day - timedelta(days=day.weekday())
    return datetime.combine(monday, time.min, tzinfo=ZONE)


def first_touch() -> dict[int, tuple[datetime, str]]:
    """Telegram id -> (first time seen, source of that first touch)."""
    from home.models import HomeEntry, HomeUserPrefs
    from users.models import BotKind, BotStart, User

    seen: dict[int, datetime] = {}
    sourced: dict[int, tuple[datetime, str]] = {}  # the earliest touch that carries a source

    def offer(tg: int | None, when, source: str) -> None:
        if not tg or when is None:
            return
        if tg not in seen or when < seen[tg]:
            seen[tg] = when
        if source and (tg not in sourced or when < sourced[tg][0]):
            sourced[tg] = (when, source)

    for tg, when, source in BotStart.objects.filter(bot=BotKind.HOUSING).values_list("telegram_user_id", "started_at", "source"):
        offer(tg, when, source or "direct")
    for tg, when, source in HomeEntry.objects.values_list("telegram_user_id", "created_at", "source"):
        offer(tg, when, source)
    first_src = dict(HomeUserPrefs.objects.exclude(first_src="").values_list("user__telegram_user_id", "first_src"))
    for tg, created, started, market in User.objects.values_list("telegram_user_id", "created_at", "first_started_at", "from_market"):
        if not market:
            offer(tg, created, "")
        offer(tg, started, "")
    from home.entry import _tag

    def source_of(tg: int) -> str:
        if tg in sourced:
            return sourced[tg][1]
        return _tag(first_src[tg]) if tg in first_src else "unknown"

    return {tg: (when, source_of(tg)) for tg, when in seen.items()}


def weeks(count: int, *, team: bool) -> list[dict]:
    from home.models import HomeEntry
    from users.models import BotKind, BotStart
    from users.team import team_ids

    skip = set() if team else team_ids()
    touch = first_touch()
    now = timezone.now()
    newest = week_start(now.astimezone(ZONE).date())
    out = []
    for back in range(count - 1, -1, -1):
        start = newest - timedelta(days=7 * back)
        end = start + timedelta(days=7)
        bot = set(BotStart.objects.filter(bot=BotKind.HOUSING, started_at__gte=start, started_at__lt=end).values_list("telegram_user_id", flat=True)) - skip
        app_rows = list(HomeEntry.objects.filter(created_at__gte=start, created_at__lt=end, telegram_user_id__isnull=False).values_list("telegram_user_id", "source"))
        app = {tg for tg, _source in app_rows} - skip
        opens = Counter(source for tg, source in app_rows if tg not in skip)
        everyone = bot | app
        new = {tg for tg in everyone if tg in touch and start <= touch[tg][0] < end}
        by_source: dict[str, int] = defaultdict(int)
        for tg in new:
            by_source[touch[tg][1]] += 1
        out.append(
            {
                "week": start.date().isoformat(),
                "partial": end > now,
                "people": len(everyone),
                "new": len(new),
                "returning": len(everyone - new),
                "bot": len(bot),
                "bot_new": len(bot & new),
                "app": len(app),
                "app_new": len(app & new),
                "new_by_source": dict(sorted(by_source.items(), key=lambda item: -item[1])),
                "opens_by_source": dict(opens.most_common()),
            }
        )
    return out


class Command(BaseCommand):
    help = "New vs returning people per week on the housing bot and Mini App, by source. Read only."

    def add_arguments(self, parser):
        parser.add_argument("--weeks", type=int, default=4)
        parser.add_argument("--team", action="store_true", help="Count the team too (left out by default).")

    def handle(self, *args, **options):
        rows = weeks(max(1, options["weeks"]), team=options["team"])
        self.stdout.write(f"Week starts Monday, America/Toronto. Team {'included' if options['team'] else 'left out'}.")
        for row in rows:
            mark = " (so far)" if row["partial"] else ""
            self.stdout.write(
                f"\n{row['week']}{mark}: people {row['people']} = new {row['new']} + returning {row['returning']}"
                f"\n  bot /start {row['bot']} (new {row['bot_new']}) · Mini App {row['app']} (new {row['app_new']})"
            )
            if row["new_by_source"]:
                self.stdout.write("  new by source: " + ", ".join(f"{k} {v}" for k, v in row["new_by_source"].items()))
            if row["opens_by_source"]:
                self.stdout.write("  app opens by source: " + ", ".join(f"{k} {v}" for k, v in row["opens_by_source"].items()))
