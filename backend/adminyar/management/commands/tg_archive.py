"""Keep our own copy of Telegram's channel data, and read the forwards admins reported.

    python manage.py tg_archive                   # every 3 hours from the host crontab (docker exec chamedoon-web ...)
    python manage.py tg_archive --forwards-only   # every hour in between: only the forwards that are due (few calls)
    python manage.py tg_archive --dry      # read and print, write nothing

Read only on Telegram: the market reader account (an admin of our channels) reads, it never sends, joins or changes.
Per run, per channel: the admin log since the last stored event (Telegram keeps it 48 h), the views of the last 7 days of
posts, and once a day the statistics graphs (views and new followers by source). Then each forward that is due: the
forwarded message (still there? which post?) and its views, which are the channel post's views. At the first FloodWait the
run stops. Plan: projects/chamedoon/exec/FORWARD-ATTRIBUTION-PROPOSAL-2026-12-01.md.
"""

from __future__ import annotations

import asyncio
import json
import random
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

from django.core.management.base import BaseCommand
from django.utils import timezone

from adminyar import forwards
from adminyar.models import ChannelAdminEvent, ChannelDayStats, ForwardLog, PostViewSnapshot
from home.models import HomeChannel

SNAPSHOT_DAYS = 7
POSTS_PER_READ = 60
PAUSE = (2.0, 4.0)
SCAN_DAYS = 3
SCAN_DIALOGS = 120
SCAN_GROUPS = 40
SCAN_MESSAGES = 60


class Flood(Exception):
    pass


def graph_days(graph) -> dict:
    """{date: {series name: value}} of one loaded StatsGraph (daily x axis in ms)."""
    data = json.loads(graph.json.data)
    names = data.get("names", {})
    columns = {col[0]: col[1:] for col in data.get("columns", [])}
    xs = columns.pop("x", [])
    out: dict = {}
    for key, values in columns.items():
        for x, value in zip(xs, values):
            if value is None:
                continue
            day = datetime.fromtimestamp(int(x) / 1000, tz=dt_timezone.utc).date()
            out.setdefault(day, {})[names.get(key, key)] = int(value)
    return out


def event_row(channel, event) -> dict:
    """What we keep of one admin-log event: kind, who, which invite link, which post."""
    action = event.action
    kind = type(action).__name__.replace("ChannelAdminLogEventAction", "")
    invite = getattr(action, "invite", None)
    message = getattr(action, "message", None) or getattr(action, "new_message", None)
    return {
        "channel": channel,
        "event_id": event.id,
        "date": event.date,
        "kind": kind[:48],
        "telegram_user_id": event.user_id,
        "invite_title": (getattr(invite, "title", None) or "")[:64],
        "invite_link": (getattr(invite, "link", None) or "")[:128],
        "message_id": getattr(message, "id", None),
    }


class Command(BaseCommand):
    help = "Archive channel admin log, statistics and post views; check reported forwards into outside groups."

    def add_arguments(self, parser):
        parser.add_argument("--dry", action="store_true", help="Read and print; write nothing.")
        parser.add_argument("--no-stats", action="store_true", help="Skip the daily statistics graphs.")
        parser.add_argument("--forwards-only", action="store_true", help="Only check the forwards that are due.")

    def handle(self, *args, **options):
        from market.telegram_history import HistoryReader

        self.dry = options["dry"]
        self.counts = {"events": 0, "snapshots": 0, "stat_days": 0, "forwards": 0, "results": 0, "errors": 0}
        channels = [] if options["forwards_only"] else list(HomeChannel.objects.filter(enabled=True).exclude(username="").order_by("pk"))
        if options["forwards_only"] and not forwards.due_checks():
            if not self.dry:
                self.results()
            self.stdout.write("tg_archive: nothing due")
            return
        reader = HistoryReader()
        reader.open()
        self.loop = reader._loop
        self.client = reader._client
        try:
            for channel in channels:
                try:
                    self.channel(channel, stats=not options["no_stats"])
                except Flood as exc:
                    self.stderr.write(f"FloodWait {exc}: run stopped")
                    break
            else:
                try:
                    self.forwards()
                    self.scan_forwards()
                except Flood as exc:
                    self.stderr.write(f"FloodWait {exc}: forwards not checked")
        finally:
            reader.close()
        if not self.dry:
            self.results()
        self.stdout.write("tg_archive: " + " ".join(f"{k}={v}" for k, v in self.counts.items()))

    # --- Telegram ----------------------------------------------------------------
    def run(self, coroutine):
        from telethon import errors

        try:
            result = self.loop.run_until_complete(coroutine)
        except errors.FloodWaitError as exc:
            raise Flood(exc.seconds) from exc
        self.loop.run_until_complete(asyncio.sleep(random.uniform(*PAUSE)))
        return result

    def channel(self, channel: HomeChannel, stats: bool) -> None:
        from telethon import types
        from telethon.tl.functions.channels import GetAdminLogRequest

        try:
            entity = self.run(self.client.get_entity(channel.username))
        except Flood:
            raise
        except Exception as exc:  # noqa: BLE001 - one channel failing must not stop the rest
            self.counts["errors"] += 1
            self.stderr.write(f"{channel.username}: {type(exc).__name__}")
            return

        # 1. admin log since the last stored event (Telegram keeps 48 h)
        last = ChannelAdminEvent.objects.filter(channel=channel).order_by("-event_id").values_list("event_id", flat=True).first() or 0
        flt = types.ChannelAdminLogEventsFilter(join=True, leave=True, invite=True, delete=True, edit=True)
        try:
            found = self.run(self.client(GetAdminLogRequest(channel=entity, q="", max_id=0, min_id=last, limit=100, events_filter=flt)))
            rows = [event_row(channel, e) for e in found.events if e.id > last]
        except Flood:
            raise
        except Exception as exc:  # noqa: BLE001
            self.counts["errors"] += 1
            self.stderr.write(f"{channel.username} admin log: {type(exc).__name__}")
            rows = []
        if rows and not self.dry:
            ChannelAdminEvent.objects.bulk_create([ChannelAdminEvent(**r) for r in rows], ignore_conflicts=True)
        self.counts["events"] += len(rows)

        # 2. views of the last week of posts (a row only when the numbers changed)
        try:
            messages = self.run(self.client.get_messages(entity, limit=POSTS_PER_READ))
        except Flood:
            raise
        except Exception as exc:  # noqa: BLE001
            self.counts["errors"] += 1
            self.stderr.write(f"{channel.username} posts: {type(exc).__name__}")
            messages = []
        cutoff = timezone.now() - timedelta(days=SNAPSHOT_DAYS)
        now = timezone.now()
        for m in messages:
            if m is None or m.views is None or m.date < cutoff:
                continue
            self.snapshot(channel, m.id, m.views, m.forwards or 0, now)

        # 3. statistics graphs, once a day per channel
        if stats and not ChannelDayStats.objects.filter(channel=channel, captured_at__gte=now - timedelta(hours=20)).exists():
            self.stats(channel, entity)

    def snapshot(self, channel, message_id: int, views: int, forwards_count: int, at) -> None:
        prev = PostViewSnapshot.objects.filter(channel=channel, message_id=message_id).order_by("-at").values_list("views", "forwards").first()
        if prev == (views, forwards_count):
            return
        if not self.dry:
            PostViewSnapshot.objects.create(channel=channel, message_id=message_id, views=views, forwards=forwards_count, at=at)
        self.counts["snapshots"] += 1

    def stats(self, channel, entity) -> None:
        from telethon import types
        from telethon.tl.functions.stats import LoadAsyncGraphRequest

        try:
            st = self.run(self.client.get_stats(entity))
        except Flood:
            raise
        except Exception as exc:  # noqa: BLE001 - e.g. a channel too small for statistics
            self.stderr.write(f"{channel.username} stats: {type(exc).__name__}")
            return
        days: dict = {}
        for field, key in (("views_by_source_graph", "views_by_source"), ("new_followers_by_source_graph", "new_followers_by_source"), ("followers_graph", "followers")):
            graph = getattr(st, field, None)
            try:
                if isinstance(graph, types.StatsGraphAsync):
                    graph = self.run(self.client(LoadAsyncGraphRequest(token=graph.token)))
                if not isinstance(graph, types.StatsGraph):
                    continue
                for day, values in graph_days(graph).items():
                    days.setdefault(day, {})[key] = values
            except Flood:
                raise
            except Exception as exc:  # noqa: BLE001
                self.stderr.write(f"{channel.username} {field}: {type(exc).__name__}")
        for day, parts in days.items():
            followers = parts.get("followers", {})
            defaults = {
                "views_by_source": parts.get("views_by_source", {}),
                "new_followers_by_source": parts.get("new_followers_by_source", {}),
                "joined": followers.get("Joined"),
                "left": followers.get("Left"),
            }
            if not self.dry:
                ChannelDayStats.objects.update_or_create(channel=channel, day=day, defaults=defaults)
            self.counts["stat_days"] += 1

    # --- forwards ------------------------------------------------------------------
    def forwards(self) -> None:
        by_id = {c.chat_id: c for c in HomeChannel.objects.exclude(chat_id__isnull=True)}
        for row in forwards.due_checks():
            group = row.group
            target = group.username or (int(f"-100{group.chat_id}") if group.chat_id else None)
            if target is None:
                continue
            now = timezone.now()
            try:
                found = self.run(self.client.get_messages(target, ids=[row.group_message_id]))
                message = found[0] if found else None
                note = "" if message else "gone"
            except Flood:
                raise
            except Exception as exc:  # noqa: BLE001 - a private group the reader is not in, a banned reader, ...
                message, note = None, f"not readable: {type(exc).__name__}"[:120]
            update: dict = {"checked_at": now, "check_note": note}
            if message is not None:
                update["alive"] = True
                fwd = getattr(message, "fwd_from", None)
                peer = getattr(getattr(fwd, "from_id", None), "channel_id", None)
                if fwd and peer and row.channel_message_id is None:
                    channel = by_id.get(int(f"-100{peer}")) or by_id.get(peer)
                    update["channel"] = channel
                    update["channel_message_id"] = getattr(fwd, "channel_post", None)
                if message.views is not None:
                    self.fill_views(row, update, message.views, now)
            elif note == "gone":
                update["alive"] = False
            if not self.dry:
                ForwardLog.objects.filter(pk=row.pk).update(**update)
            self.counts["forwards"] += 1

    def scan_forwards(self) -> None:
        """Read only: the groups this account is already in, newest activity first, for forwards of our channel posts
        (admins do not report every forward). Joins nothing, writes nothing to Telegram. Stops at the first FloodWait."""
        by_id = {c.chat_id: c for c in HomeChannel.objects.exclude(chat_id__isnull=True)}
        if not by_id:
            return
        cutoff = timezone.now() - timedelta(days=SCAN_DAYS)
        groups = 0
        for dialog in self.run_iter(self.client.get_dialogs(limit=SCAN_DIALOGS)):
            if not dialog.is_group or (dialog.date and dialog.date < cutoff) or groups >= SCAN_GROUPS:
                continue
            groups += 1
            try:
                messages = self.run(self.client.get_messages(dialog.entity, limit=SCAN_MESSAGES))
            except Flood:
                raise
            except Exception as exc:  # noqa: BLE001 - one unreadable group never stops the scan
                self.counts["errors"] += 1
                self.stderr.write(f"scan {dialog.id}: {type(exc).__name__}")
                continue
            for message in messages:
                fwd = getattr(message, "fwd_from", None)
                peer = getattr(getattr(fwd, "from_id", None), "channel_id", None)
                if not fwd or not peer or message.date < cutoff:
                    continue
                channel = by_id.get(int(f"-100{peer}")) or by_id.get(peer)
                if channel is None or self.dry:
                    continue
                entity = dialog.entity
                if forwards.record_scanned(username=getattr(entity, "username", None) or "", chat_id=getattr(entity, "id", None), title=dialog.name or "",
                                           message_id=message.id, posted_at=message.date, channel=channel, channel_post=getattr(fwd, "channel_post", None)):
                    self.counts["scanned"] = self.counts.get("scanned", 0) + 1

    def run_iter(self, awaitable):
        return self.run(awaitable)

    @staticmethod
    def fill_views(row: ForwardLog, update: dict, views: int, now) -> None:
        """The copy shows the post's own counter. Start = before the forward (snapshot) or the first read; then 24 h and 48 h."""
        if row.views_start is None:
            before = None
            channel = update.get("channel") or row.channel
            post = update.get("channel_message_id") or row.channel_message_id
            if channel and post:
                before = PostViewSnapshot.objects.filter(channel=channel, message_id=post, at__lte=row.posted_at).order_by("-at").first()
            update["views_start"], update["views_start_at"] = (before.views, before.at) if before else (views, now)
        age = now - row.posted_at
        if row.views_24h is None and age >= timedelta(hours=24):
            update["views_24h"] = views
        if row.views_48h is None and age >= timedelta(hours=48):
            update["views_48h"] = views

    def results(self) -> None:
        """Tell each admin how their forward did, once its 24 h number is in."""
        from adminyar import conf, report
        from home.bot import BotError, call

        token = conf.token()
        if not token:
            return
        due = ForwardLog.objects.filter(reported_at__isnull=True, admin_user__isnull=False, posted_at__lte=timezone.now() - timedelta(hours=24)).filter(
            posted_at__gte=timezone.now() - timedelta(days=4)
        ).select_related("group", "admin_user")
        for row in due:
            ready = row.views_24h is not None or row.alive is False or "not readable" in row.check_note
            if not ready:
                continue  # the 24 h read has not happened yet
            try:
                call("sendMessage", {"chat_id": row.admin_user.telegram_user_id, "text": report.forward_result(row), "disable_web_page_preview": True}, token=token, timeout=20)
            except BotError:
                continue
            ForwardLog.objects.filter(pk=row.pk).update(reported_at=timezone.now())
            self.counts["results"] += 1
