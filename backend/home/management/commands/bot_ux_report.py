"""Did the button bot help? The housing bot's UX numbers for a window, next to the baseline from before the change.

    python manage.py bot_ux_report                       # the last 7 days, team left out
    python manage.py bot_ux_report --since 2026-12-01 --until 2026-12-08
    python manage.py bot_ux_report --days 14 --json      # for the scheduled check

Reads only: home.HomeBotMessage (every screen the bot sent has its own `kind`, every tap is an inbound `button` row),
home.HomeEntry (Mini App opens with `src-bot-<screen>`), users.User (is_team). Old rows (before the button bot) are
read by their text, so the same numbers come out of any window that the log retention still keeps.

The baseline is frozen here: the 86 conversations of 2026-11-08..2026-11-30 (72 people with /start), counted by hand
and script for projects/chamedoon/exec/BOT-UX-PROPOSAL-2026-11-30.md. Rates are per 100 people with /start, so
windows of any length compare.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

ZONE = ZoneInfo("America/Toronto")

BASELINE = {
    "window": "2026-11-08..2026-11-30",
    "starters": 72,
    "start_only_pct": 50.0,
    "engaged_pct": 50.0,
    "misroute_per100": 13.9,  # 10 seekers sent into the post flow
    "typed_joined_per100": 12.5,  # 9 «عضو شدم» typed
    "gate_ok_first_try_pct": 0.0,  # 0 of 8
    "off_topic_per100": 18.1,  # 13
    "not_text_per100": 22.2,  # 16 «نمی‌تونم بخونم»
    "wall_drop_per100": 12.5,  # 9 left on an unanswered question
    "results_per100": 43.1,  # 31
    "alerts_per100": 6.9,  # 5
    "posts_per100": 8.3,  # 6
    "dup_posts": 1,
    "support_tickets": 0,
    "app_opens_from_bot": None,  # not tracked before 2026-11-30
    "taps_per_starter": None,  # taps were not logged before the button bot
}
# Where the change should take each number. None: no goal, just watch.
GOALS = {
    "start_only_pct": ("<", 30.0),
    "engaged_pct": (">", 70.0),
    "misroute_per100": ("<", 2.0),
    "typed_joined_per100": ("<", 3.0),
    "gate_ok_first_try_pct": (">", 70.0),
    "off_topic_per100": ("<", 5.0),
    "not_text_per100": ("<", 3.0),
    "wall_drop_per100": ("<", 5.0),
    "results_per100": (">", 43.1),
    "alerts_per100": (">", 10.0),
    "dup_posts": ("<", 1),
    "app_opens_from_bot": (">", 0),
}
LABELS = {
    "start_only_pct": "فقط /start زدند و رفتند (٪)",
    "engaged_pct": "بعد از /start دکمه زدند یا نوشتند (٪)",
    "misroute_per100": "جوینده‌ای که به ثبت آگهی رفت (در ۱۰۰ نفر)",
    "typed_joined_per100": "«عضو شدم» تایپی (در ۱۰۰ نفر)",
    "gate_ok_first_try_pct": "قفل عضویت: تأیید در بار اول (٪)",
    "off_topic_per100": "جواب «متوجه نشدم» (در ۱۰۰ نفر)",
    "not_text_per100": "جواب «فقط متن می‌فهمم» (در ۱۰۰ نفر)",
    "wall_drop_per100": "رها کردن روی یک سؤال (در ۱۰۰ نفر)",
    "results_per100": "نتیجه‌ی جستجو دیدند (در ۱۰۰ نفر)",
    "alerts_per100": "گوش به زنگ ساختند (در ۱۰۰ نفر)",
    "posts_per100": "آگهی ثبت کردند (در ۱۰۰ نفر)",
    "dup_posts": "آگهی تکراری (تعداد)",
    "support_tickets": "تیکت پشتیبانی از ربات (تعداد)",
    "app_opens_from_bot": "ورود به مینی‌اپ از دکمه‌های ربات (نفر)",
    "taps_per_starter": "دکمه به ازای هر نفر",
}

OLD = {
    "off_topic": "من فقط توی کار خونه",
    "not_text": "این رو نمی‌تونم بخونم",
    "posted": "ثبت شد",
    "alert": ("🔔 خیالتون راحت", "🔔 این گوش به زنگ رو از قبل"),
    "gate": "عضو کانال چمدون",
    "post_wall": ("عالی 🙌 این‌ها رو بگید", "فقط این‌ها مونده"),
    "search_wall": ("چند تا چیز بگید", "بگید دنبال چی هستید"),
}
POST_KINDS = {"post_ask", "own_choice", "post_city", "post_type", "post_price", "gate", "phone", "photos", "preview"}
ASK_KINDS = {"ask_city", "ask_type", "ask_budget", "alert_ask", "post_ask", "post_city", "post_type", "post_price", "photos", "gate", "phone"}
SEEK = re.compile(r"دنبال|اتاق می‌?خوا|خونه می‌?خوا|نیاز به خونه|خونه لازم")
POST_WORDS = re.compile(r"آگهی|اگهی|پست|اجاره\s*(?:می)?\s*‌?دم|اجاره\s*بدم")
JOINED = re.compile(r"عضو\s*‌?\s*شدم|جوین\s*شدم")


def is_out(row, kinds: set[str] | str, old: str | tuple = ()) -> bool:
    if row.direction != "out":
        return False
    kinds = {kinds} if isinstance(kinds, str) else kinds
    if row.kind in kinds:
        return True
    olds = (old,) if isinstance(old, str) else old
    return any(prefix and row.text.startswith(prefix) for prefix in olds)


def is_wall(row) -> bool:
    if row.direction != "out":
        return False
    return row.kind in ASK_KINDS or any(prefix in row.text for prefix in (*OLD["post_wall"], *OLD["search_wall"]))


def measure(since: datetime, until: datetime, *, team: bool = False) -> dict:
    from home.models import HomeBotMessage, HomeEntry
    from users.models import User

    team_ids = set() if team else set(User.objects.filter(is_team=True).exclude(telegram_user_id=None).values_list("telegram_user_id", flat=True))
    rows = HomeBotMessage.objects.filter(created_at__gte=since, created_at__lt=until).order_by("telegram_user_id", "created_at", "id")
    by_user: dict[int, list] = defaultdict(list)
    for row in rows.only("telegram_user_id", "direction", "kind", "text", "created_at"):
        if row.telegram_user_id not in team_ids:
            by_user[row.telegram_user_id].append(row)

    starters, start_only, engaged = set(), set(), set()
    misroute = typed_joined = off_topic = not_text = wall_drop = results = alerts = posts = dup_posts = tickets = 0
    gate_users, gate_first_ok = 0, 0
    taps = Counter()
    for user_id, convo in by_user.items():
        inbound = [row for row in convo if row.direction == "in"]
        if any(row.kind == "command" and row.text.startswith("/start") for row in inbound):
            starters.add(user_id)
            moved = [row for row in inbound if row.kind != "command"]
            (engaged if moved else start_only).add(user_id)
        posted_at = []
        first_gate_answer = None
        for index, row in enumerate(convo):
            if row.direction == "in" and row.kind == "button":
                taps[re.sub(r"\d+", "#", row.text)] += 1
            if row.direction == "in" and row.kind == "text":
                if JOINED.search(row.text):
                    typed_joined += 1
                if SEEK.search(row.text) and not POST_WORDS.search(row.text):
                    after = next((later for later in convo[index + 1 :] if later.direction == "out"), None)
                    if after is not None and (after.kind in POST_KINDS or any(prefix in after.text for prefix in OLD["post_wall"])):
                        misroute += 1
            if is_out(row, "offtopic", OLD["off_topic"]):
                off_topic += 1
            if is_out(row, "not_text", OLD["not_text"]):
                not_text += 1
            if is_out(row, {"results", "results_none"}) or (row.direction == "out" and row.kind == "results"):
                results += 1
            if is_out(row, "alert_saved", OLD["alert"]):
                alerts += 1
            if is_out(row, "posted", OLD["posted"]):
                posts += 1
                posted_at.append(row.created_at)
            if is_out(row, "support_ok"):
                tickets += 1
            if first_gate_answer is None and row.direction == "out" and row.kind in {"gate_ok", "gate_no"}:
                first_gate_answer = row.kind
        if any(is_out(row, "gate", OLD["gate"]) for row in convo):
            gate_users += 1
            gate_first_ok += first_gate_answer == "gate_ok"
        dup_posts += sum(1 for a, b in zip(posted_at, posted_at[1:]) if (b - a) <= timedelta(minutes=30))
        if convo and is_wall(convo[-1]) and convo[-1].created_at < until - timedelta(hours=24):
            wall_drop += 1

    opens = HomeEntry.objects.filter(created_at__gte=since, created_at__lt=until, source__startswith="bot")
    if team_ids:
        opens = opens.exclude(telegram_user_id__in=team_ids)
    open_sources = Counter(opens.values_list("source", flat=True))
    open_people = opens.exclude(telegram_user_id=None).values("telegram_user_id").distinct().count()

    count = len(starters)

    def per100(value: int) -> float | None:
        return round(100 * value / count, 1) if count else None

    return {
        "window": f"{since.astimezone(ZONE).date()}..{(until - timedelta(seconds=1)).astimezone(ZONE).date()}",
        "starters": count,
        "start_only_pct": per100(len(start_only)),
        "engaged_pct": per100(len(engaged)),
        "misroute_per100": per100(misroute),
        "typed_joined_per100": per100(typed_joined),
        "gate_ok_first_try_pct": round(100 * gate_first_ok / gate_users, 1) if gate_users else None,
        "off_topic_per100": per100(off_topic),
        "not_text_per100": per100(not_text),
        "wall_drop_per100": per100(wall_drop),
        "results_per100": per100(results),
        "alerts_per100": per100(alerts),
        "posts_per100": per100(posts),
        "dup_posts": dup_posts,
        "support_tickets": tickets,
        "app_opens_from_bot": open_people,
        "taps_per_starter": round(sum(taps.values()) / count, 2) if count else None,
        "detail": {
            "people_in_log": len(by_user),
            "gate_people": gate_users,
            "taps": dict(taps.most_common(25)),
            "app_open_sources": dict(open_sources.most_common()),
        },
    }


def verdict(name: str, value) -> str:
    goal = GOALS.get(name)
    if goal is None or value is None:
        return ""
    sign, target = goal
    met = value < target if sign == "<" else value > target
    return "✅" if met else "⚠️"


class Command(BaseCommand):
    help = "The housing bot's UX numbers for a window, next to the baseline of 2026-11-08..30 (read only)."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--since", help="First day, YYYY-MM-DD (America/Toronto).")
        parser.add_argument("--until", help="Day after the last one, YYYY-MM-DD. Default: tomorrow.")
        parser.add_argument("--days", type=int, default=7, help="Window length when --since is not given.")
        parser.add_argument("--team", action="store_true", help="Count our own people too.")
        parser.add_argument("--json", action="store_true", help="One JSON object: baseline, now, goals.")

    def handle(self, *args, **options) -> None:
        today = timezone.now().astimezone(ZONE).date()
        try:
            until_day = datetime.strptime(options["until"], "%Y-%m-%d").date() if options["until"] else today + timedelta(days=1)
            since_day = datetime.strptime(options["since"], "%Y-%m-%d").date() if options["since"] else until_day - timedelta(days=options["days"])
        except ValueError as exc:
            raise CommandError(f"bad date: {exc}") from exc
        since = datetime.combine(since_day, time.min, tzinfo=ZONE)
        until = datetime.combine(until_day, time.min, tzinfo=ZONE)
        now = measure(since, until, team=options["team"])
        if options["json"]:
            goals = {name: {"sign": sign, "target": target} for name, (sign, target) in GOALS.items()}
            self.stdout.write(json.dumps({"baseline": BASELINE, "now": now, "goals": goals, "labels": LABELS}, ensure_ascii=False, default=str))
            return
        self.stdout.write(f"Housing bot UX · now {now['window']} ({now['starters']} people with /start) vs baseline {BASELINE['window']} ({BASELINE['starters']})")
        for name, label in LABELS.items():
            before, after = BASELINE.get(name), now.get(name)
            goal = GOALS.get(name)
            target = f"{goal[0]} {goal[1]}" if goal else ""
            self.stdout.write(f"{verdict(name, after) or '  '} {label}: {before if before is not None else '-'} -> {after if after is not None else '-'}  {target}")
        self.stdout.write(f"taps: {now['detail']['taps']}")
        self.stdout.write(f"Mini App opens from bot screens: {now['detail']['app_open_sources']}")
