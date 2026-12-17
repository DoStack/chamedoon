"""The 15-minute tick on bigde-vps (spec §3): per chat, what is due in its local time and not sent yet.

Idempotent by `home_contentpost (kind, chat_id, period_key)`: the row is claimed before the work starts, so two ticks never send twice.
A missed slot is still sent up to 3 hours late, then dropped.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from django.utils import timezone

from home import bot
from home.content import daily as daily_view
from home.content import data, render, send, voice
from home.content import monthly as monthly_view
from home.content import weekly as weekly_view
from home.content.text import city_slug
from home.models import ContentKind, HomeChannel, HomeChannelCount, HomeContentPost, HomeSettings

logger = logging.getLogger(__name__)

TZ = {"toronto": "America/Toronto", "montreal": "America/Toronto", "vancouver": "America/Vancouver"}
DEFAULT_TZ = "Europe/Berlin"
DAILY_HOUR = 20
WEEKLY_DAY, WEEKLY_HOUR = 6, 18  # Sunday 18:00 local (spec §2.3)
MONTHLY_HOUR = 18  # 1st of the month, 18:00 local (spec §2.4)
# Sunday, country channel local time (spec §2.5): DE 19:00 Berlin; CA 21:15 Toronto, after Vancouver's 18:00 PT weekly,
# so every row is that city's own posted weekly.
COUNTRY_SLOT = {"CA": (21, 15), "DE": (19, 0)}
LATE = timedelta(hours=3)
STALE_CLAIM = timedelta(minutes=40)
MAX_TRIES = 3


def tz_of(channel: HomeChannel) -> ZoneInfo:
    if not channel.city:
        return ZoneInfo("America/Toronto" if channel.country == "CA" else DEFAULT_TZ)
    return ZoneInfo(TZ.get(city_slug(channel.city), DEFAULT_TZ))


def music() -> Path:
    return Path(os.environ.get("CONTENT_MUSIC") or "/content/music/daily_theme.mp3")


def work_dir() -> Path:
    return Path(os.environ.get("CONTENT_DIR") or tempfile.gettempdir()) / "content"


def city_channels() -> list[HomeChannel]:
    return list(HomeChannel.objects.filter(enabled=True).exclude(city="").exclude(chat_id__isnull=True).order_by("id"))


def daily_due(channel: HomeChannel, now: datetime) -> str | None:
    """The period key when the channel's 20:00 local slot has passed less than 3 h ago."""
    local = now.astimezone(tz_of(channel))
    slot = local.replace(hour=DAILY_HOUR, minute=0, second=0, microsecond=0)
    return f"{local:%Y%m%d}" if slot <= local < slot + LATE else None


def weekly_due(channel: HomeChannel, now: datetime) -> tuple[str, datetime] | None:
    """(ISO week key, slot) when the channel's Sunday 18:00 slot passed less than 3 h ago."""
    local = now.astimezone(tz_of(channel))
    if local.weekday() != WEEKLY_DAY:
        return None
    slot = local.replace(hour=WEEKLY_HOUR, minute=0, second=0, microsecond=0)
    if not slot <= local < slot + LATE:
        return None
    return weekly_view.period_key(weekly_view.week_start(slot).date()), slot


def country_channels() -> list[HomeChannel]:
    return list(HomeChannel.objects.filter(enabled=True, city="").exclude(chat_id__isnull=True).order_by("id"))


def monthly_due(channel: HomeChannel, now: datetime) -> tuple[str, datetime] | None:
    """(yyyymm of the month just ended, slot) on the 1st at 18:00 local, for 3 h."""
    local = now.astimezone(tz_of(channel))
    if local.day != 1:
        return None
    slot = local.replace(hour=MONTHLY_HOUR, minute=0, second=0, microsecond=0)
    if not slot <= local < slot + LATE:
        return None
    start, _end = monthly_view.month_window(slot)
    return f"{start:%Y%m}", slot


def country_due(channel: HomeChannel, now: datetime) -> tuple[str, datetime] | None:
    local = now.astimezone(tz_of(channel))
    if local.weekday() != WEEKLY_DAY:
        return None
    hour, minute = COUNTRY_SLOT.get(channel.country, (19, 0))
    slot = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if not slot <= local < slot + LATE:
        return None
    return weekly_view.period_key(weekly_view.week_start(slot).date()), slot


def run_still(row: HomeContentPost, view, template: str, chat, name: str) -> HomeContentPost:
    """Still image + caption (monthly, country weekly). No video, no group post."""
    out = work_dir() / f"{name}_{row.period_key}"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True, exist_ok=True)
    png = render.still(template, view.card, out, name)
    ids = send.photos(chat, [png], view.caption)
    row.message_id, row.message_ids, row.sent_at, row.media_path = ids[0], ids, timezone.now(), str(png)
    row.payload, row.error = {**(row.payload or {}), **view.payload, "format": "photo"}, ""
    row.save(update_fields=["message_id", "message_ids", "sent_at", "payload", "error", "media_path"])
    return row


def claim(kind: str, channel: HomeChannel, period: str, now: datetime) -> HomeContentPost | None:
    """The row to work on, or None when it is sent, skipped, given up, or another tick holds it."""
    try:
        with transaction.atomic():
            return HomeContentPost.objects.create(kind=kind, chat_id=channel.chat_id, channel=channel, period_key=period, payload={"tries": 1, "claimed_at": now.isoformat()})
    except IntegrityError:
        pass
    with transaction.atomic():
        row = HomeContentPost.objects.select_for_update().get(kind=kind, chat_id=channel.chat_id, period_key=period)
        tries = int((row.payload or {}).get("tries") or 0)
        if row.sent_at or (row.payload or {}).get("skipped") or tries >= MAX_TRIES:
            return None
        if not row.error and str((row.payload or {}).get("claimed_at", "")) > (now - STALE_CLAIM).isoformat():
            return None  # another tick is working on it
        row.payload = {**(row.payload or {}), "tries": tries + 1, "claimed_at": now.isoformat()}
        row.error = ""
        row.save(update_fields=["payload", "error"])
        return row


def run_daily(channel: HomeChannel, row: HomeContentPost, now: datetime, *, chat=None, channels=None) -> HomeContentPost:
    """Numbers -> album (video with voice + music, stats image) -> send. Video failure falls back to the still card; never a skipped post."""
    local_day = now.astimezone(tz_of(channel)).date()
    numbers = data.daily(channel, now, channels)
    view = daily_view.build(numbers, local_day, channel.username)
    payload = {**(row.payload or {}), **view.payload, "local_day": local_day.isoformat()}
    if numbers.skip:
        row.payload = {**payload, "skipped": True}
        row.error = f"skipped: {numbers.n} new listings (< {data.MIN_DAILY})"
        row.save(update_fields=["payload", "error"])
        return row
    out = work_dir() / f"{city_slug(channel.city)}_{row.period_key}"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True, exist_ok=True)
    target = chat if chat is not None else channel.chat_id
    stats_png = render.still("stats.html", view.stats, out, "stats")
    try:
        silent, card_png, cover, thumb = render.video("daily.html", view.card, out, "card", daily_view.ANIM_SECONDS)
        clip, check = voice.checked_voice(view.script, view.expected, out / "voice.mp3")
        payload["voice"] = check
        final = out / "daily.mp4"
        seconds = voice.mix(silent, clip, music(), final, daily_view.ANIM_SECONDS)
        ids = send.album(target, final, cover, thumb, seconds, stats_png, view.caption)
        payload["format"] = "album" if clip else "album_music_only"
        row.media_path = str(final)
    except bot.BotError:
        raise
    except Exception as exc:  # noqa: BLE001 - render or audio broke: still card, same caption
        logger.exception("daily video failed for %s", channel.username)
        payload["video_error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        card_png = out / "card.png"
        if not card_png.exists():
            card_png = render.still("daily.html", view.card, out, "card")
        ids = send.photos(target, [card_png, stats_png], view.caption)
        payload["format"] = "photos"
    row.message_id, row.message_ids, row.sent_at = ids[0], ids, timezone.now()
    row.payload, row.error = payload, ""
    row.save(update_fields=["message_id", "message_ids", "sent_at", "payload", "error", "media_path"])
    return row


def run_weekly(channel: HomeChannel, row: HomeContentPost, slot: datetime, *, chat=None, channels=None) -> HomeContentPost:
    """Weekly album: card video (voice + music) then the per-day chart. Never posted to the linked group (§2.0)."""
    view = weekly_view.build(channel, slot, channels)
    payload = {**(row.payload or {}), **view.payload}
    if view.payload["total"] < data.MIN_DAILY:
        row.payload = {**payload, "skipped": True}
        row.error = f"skipped: {view.payload['total']} listings this week"
        row.save(update_fields=["payload", "error"])
        return row
    out = work_dir() / f"{city_slug(channel.city)}_{row.period_key}"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True, exist_ok=True)
    target = chat if chat is not None else channel.chat_id
    days_png = render.still("days.html", view.days, out, "days")
    try:
        silent, _png, cover, thumb = render.video("weekly.html", view.card, out, "week", weekly_view.ANIM_SECONDS)
        clip, check = voice.checked_voice(view.script, view.expected, out / "voice.mp3", voice.weekly_engine())
        payload["voice"] = check
        final = out / "weekly.mp4"
        seconds = voice.mix(silent, clip, music(), final, weekly_view.ANIM_SECONDS)
        ids = send.album(target, final, cover, thumb, seconds, days_png, view.caption)
        payload["format"] = "album" if clip else "album_music_only"
        row.media_path = str(final)
    except bot.BotError:
        raise
    except Exception as exc:  # noqa: BLE001 - still images, same caption: never skip the weekly
        logger.exception("weekly video failed for %s", channel.username)
        payload["video_error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        week_png = out / "week.png"
        if not week_png.exists():
            week_png = render.still("weekly.html", view.card, out, "week")
        ids = send.photos(target, [week_png, days_png], view.caption)
        payload["format"] = "photos"
    row.message_id, row.message_ids, row.sent_at = ids[0], ids, timezone.now()
    row.payload, row.error = payload, ""
    row.save(update_fields=["message_id", "message_ids", "sent_at", "payload", "error", "media_path"])
    return row


def _attempt(report: dict, kind: str, channel: HomeChannel, period: str, now: datetime, run) -> HomeContentPost | None:
    row = claim(kind, channel, period, now)
    if row is None:
        return None
    try:
        row = run(row)
    except Exception as exc:  # noqa: BLE001 - one city must not stop the others
        row.error = f"{type(exc).__name__}: {str(exc)[:400]}"
        row.payload = {**(row.payload or {}), "trace": traceback.format_exc()[-1500:]}
        row.save(update_fields=["error", "payload"])
        report["failed"].append([kind, channel.username, row.error])
        return row
    if row.sent_at:
        report["sent"].append([kind, channel.username, f"https://t.me/{channel.username}/{row.message_id}"])
    else:
        report["skipped"].append([kind, channel.username, row.error])
    return row


def switch_off_single_posts() -> bool:
    """Spec §1: per-listing channel posts stop in the deploy that sends the first automatic daily."""
    settings_row = HomeSettings.load()
    if not settings_row.publish_enabled:
        return False
    settings_row.publish_enabled = False
    settings_row.save(update_fields=["publish_enabled"])
    logger.warning("publish_enabled switched off: the first automatic daily digest went out")
    return True


def count_members(now: datetime) -> int:
    """Members of every housing channel, once a day (spec §6, §7 baseline)."""
    stored = 0
    for channel in HomeChannel.objects.filter(enabled=True).exclude(chat_id__isnull=True):
        if HomeChannelCount.objects.filter(chat_id=channel.chat_id, day=now.date()).exists():
            continue
        try:
            members = int(bot.call("getChatMemberCount", {"chat_id": channel.chat_id}))
        except bot.BotError:
            continue
        HomeChannelCount.objects.get_or_create(chat_id=channel.chat_id, day=now.date(), defaults={"members": members})
        stored += 1
    return stored


def feed_posts_live() -> bool:
    """The daily digest is replaced by the home posts as soon as the first one has been sent."""
    from home.feedposts import plan as feed_plan

    return feed_plan.live()


def tick(now: datetime | None = None, *, kinds: set[str] | None = None) -> dict:
    now = now or timezone.now()
    explicit_kinds = kinds
    kinds = kinds or {ContentKind.DAILY, ContentKind.WEEKLY, ContentKind.MONTHLY, ContentKind.COUNTRY}
    report: dict = {"at": now.isoformat(), "sent": [], "skipped": [], "failed": []}
    channels = city_channels()
    digest = not feed_posts_live()
    for channel in channels:
        if digest and ContentKind.DAILY in kinds and (period := daily_due(channel, now)):
            row = _attempt(report, ContentKind.DAILY, channel, period, now, lambda row, c=channel: run_daily(c, row, now, channels=channels))
            if row is not None and row.sent_at and switch_off_single_posts():
                report["publish_enabled"] = False
        if ContentKind.WEEKLY in kinds and (due := weekly_due(channel, now)):
            period, slot = due
            _attempt(report, ContentKind.WEEKLY, channel, period, now, lambda row, c=channel, s=slot: run_weekly(c, row, s, channels=channels))
    for channel in channels:
        if ContentKind.MONTHLY in kinds and (due := monthly_due(channel, now)):
            period, slot = due
            start, end = monthly_view.month_window(slot)
            _attempt(report, ContentKind.MONTHLY, channel, period, now,
                     lambda row, c=channel, a=start, b=end: run_still(row, monthly_view.build_monthly(c, a, b, channels=channels), "monthly.html", c.chat_id, f"mo_{city_slug(c.city)}"))
    if ContentKind.COUNTRY in kinds:
        for channel in country_channels():
            if due := country_due(channel, now):
                period, slot = due
                _attempt(report, ContentKind.COUNTRY, channel, period, now,
                         lambda row, c=channel, s=slot: run_still(row, monthly_view.build_country(c, s, channels), "country.html", c.chat_id, f"cc_{c.country.lower()}"))
    try:
        report["member_counts"] = count_members(now)
    except Exception as exc:  # noqa: BLE001
        report["member_counts"] = f"failed: {exc}"
    if explicit_kinds is None:
        try:
            from home.feedposts import plan as feed_plan

            report["feed_posts"] = feed_plan.tick(now)
        except Exception as exc:  # noqa: BLE001 - home posts never stop the weekly, monthly and country posts
            logger.exception("feedposts tick failed")
            report["feed_posts"] = f"failed: {exc}"
    return report
