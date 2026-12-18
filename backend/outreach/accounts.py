"""The sending accounts: each has its own limits and its own pause, and a limited account hands over to the next.

Sending goes through `claim_for_account` only. Telegram's limits are per account, so a flood pauses only that account
(Mohammad, 2026-11-06). Two PEER_FLOODs of one account in 7 days switch it off. Everything stops only when no account
can send any more; only a person clears that stop.
"""

from __future__ import annotations

import random
import re
from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from outreach import conf
from outreach.models import FIRST_CONTACT_KINDS, OutreachAccount, OutreachAccountEvent, OutreachKind, OutreachMessage, OutreachStatus
from outreach.notify import tell_mohammad
from outreach.services import ATTEMPTED_STATUSES, PEER_FLOOD, PEER_FLOOD_PAUSE, claim_next_message

ACCOUNT_NAME = re.compile(r"^[a-z0-9_-]{1,32}$")
# One first message every 15 to 25 minutes per account, at random (Mohammad, 2026-11-06, after two floods).
# An account with its own gap waits a random time between that gap and twice it.
GAP_JITTER_MINUTES = (15, 25)
SESSION_INVALID = "SESSION_INVALID"
FLOOD_WAIT = "FLOOD_WAIT"
FLOOD_WINDOW = timedelta(days=7)
# PEER-FLOOD F3 (Mohammad, 2026-11-17: "Both F2 and F3"): only these accounts send cold first messages. Every other
# account answers chats only, until it has gone CLEAN_DAYS in a row without a flood or limit; then it gets first
# messages back at its own first_daily_cap (2 for the fresh accounts).
COLD_DM_ACCOUNTS = {"monis", "fateme"}  # fateme: old account like monis (Mohammad, 2026-11-24)
CLEAN_DAYS = timedelta(days=7)
LIMIT_CODES = ("PEER_FLOOD", "PEER_FLOOD_FREE", "FLOOD_WAIT", "LIMITED_BY_ADMIN")
ROLE = "ROLE"


# Per-account settings a person or a rule may change. Each change writes one event: code SETTING (or JOB for a job
# switch), `actor` = who, detail = field, old -> new, and why (autopilot brief, 2026-12-17).
SETTING = "SETTING"
JOB = "JOB"
TRACKED_FIELDS = (
    "enabled",
    "daily_limit",
    "hourly_limit",
    "min_gap_minutes",
    "first_daily_cap",
    "fresh_hours",
    "flood_hold_next_morning",
    "job_first_messages",
    "job_replies",
    "job_groups",
)
JOB_FIELDS = ("job_first_messages", "job_replies", "job_groups")
# 3 PEER_FLOODs of one account with no first message sent in between: it loses the first-message job by itself and
# keeps its replies (Mohammad, 2026-12-17; sara and saeid).
FLOOD_STREAK_LIMIT = 3
FLOOD_STREAK_CODES = ("PEER_FLOOD", "PEER_FLOOD_FREE")


def log_change(account: OutreachAccount, field: str, old, new, *, actor: str, why: str) -> OutreachAccountEvent:
    """One event for one changed setting: who changed it, what, and why."""
    shown = lambda value: "-" if value is None else ("on" if value is True else "off" if value is False else str(value))  # noqa: E731
    detail = f"{field}: {shown(old)} -> {shown(new)}; why: {why or '-'}"
    return OutreachAccountEvent.objects.create(
        account=account, code=JOB if field in JOB_FIELDS else SETTING, detail=detail[:300], actor=(actor or "admin")[:64]
    )


def flood_streak(account: OutreachAccount) -> int:
    """PEER_FLOODs since this account last sent a first message successfully, or since a person last switched its
    first-message job back on (a person's yes starts a fresh count)."""
    since = (
        OutreachMessage.objects.filter(account=account, status=OutreachStatus.SENT, conversation__isnull=True, kind__in=[*FIRST_CONTACT_KINDS, OutreachKind.P1G])
        .order_by("-sent_at")
        .values_list("sent_at", flat=True)
        .first()
    )
    back_on = (
        account.events.filter(code=JOB, detail__startswith="job_first_messages: off -> on")
        .exclude(actor__startswith="rule:")
        .order_by("-created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    since = max([moment for moment in (since, back_on) if moment], default=None)
    floods = account.events.filter(code__in=FLOOD_STREAK_CODES)
    if since is not None:
        floods = floods.filter(created_at__gt=since)
    return floods.count()


def apply_flood_streak(account: OutreachAccount) -> bool:
    """Switch the first-message job off after FLOOD_STREAK_LIMIT PEER_FLOODs in a row. Replies stay on. True when it did."""
    if not account.job_first_messages or flood_streak(account) < FLOOD_STREAK_LIMIT:
        return False
    account.job_first_messages = False
    account.save(update_fields=["job_first_messages"])
    log_change(
        account, "job_first_messages", True, False, actor="rule:peer_flood_x3",
        why=f"{FLOOD_STREAK_LIMIT} PEER_FLOOD in a row, no first message sent in between; replies stay on",
    )
    return True


def clean_account_name(value) -> str:
    return str(value or "").strip().lstrip("@").lower()


def texts_since(account: OutreachAccount, since: datetime) -> int:
    return OutreachMessage.objects.filter(account=account, status__in=ATTEMPTED_STATUSES, claimed_at__gte=since).count()


def attempted_since(account: OutreachAccount, since: datetime) -> int:
    """Texts and intro videos alike: each is one message to Telegram."""
    texts = OutreachMessage.objects.filter(account=account, status__in=ATTEMPTED_STATUSES, claimed_at__gte=since).count()
    videos = OutreachMessage.objects.filter(account=account, video_sent_at__gte=since).count()
    return texts + videos


def unreplied_since(account: OutreachAccount, since: datetime) -> int:
    """Messages this account sent since then that nobody answered: the budget counts only these. A video goes only to
    someone who answered, so it never counts."""
    return OutreachMessage.objects.filter(account=account, status__in=ATTEMPTED_STATUSES, claimed_at__gte=since, replied_at__isnull=True).count()


def attempted_today_for(account: OutreachAccount, now: datetime) -> int:
    return attempted_since(account, now - timedelta(hours=24))


def next_pause(account: OutreachAccount) -> timedelta:
    gap = conf.account_gap(account)
    if gap:
        return gap * random.uniform(1, 2)
    return timedelta(minutes=random.uniform(*GAP_JITTER_MINUTES))


def account_gate(account: OutreachAccount, now: datetime, *, need: int = 1, video: bool = False) -> str:
    """Empty string when this account may send `need` messages now, else why not. A video skips the pace."""
    if not account.enabled:
        return "account_disabled"
    if not account.session_ok:
        return "account_session"
    if account.paused_until and account.paused_until > now:
        return "account_paused"
    daily = conf.account_daily_limit(account, now)
    if daily and unreplied_since(account, now - timedelta(hours=24)) + need > daily:
        return "account_daily_limit"
    if video:
        return ""
    if account.first_daily_cap is not None and texts_since(account, now - timedelta(hours=24)) + need > account.first_daily_cap:
        # This account's own cap on first messages, answered or not (monis, Mohammad 2026-11-09).
        return "account_first_cap"
    hourly = conf.account_hourly_limit(account)
    # The hourly cap is for first messages. A video goes into a live chat, so it is a reply and takes no slot
    # (Mohammad, 2026-11-08: messages to people who replied do not count).
    if hourly and texts_since(account, now - timedelta(hours=1)) + need > hourly:
        return "account_hourly_limit"
    gap = conf.account_gap(account)
    if gap and account.last_sent_at and account.last_sent_at > now - gap:
        return "account_gap"
    if account.next_send_at and account.next_send_at > now:
        return "account_gap"
    return ""


STATE = "STATE"


def claim_for_account(name, now: datetime | None = None) -> tuple[OutreachMessage | None, str]:
    """Claim the next message for `name`, and log each change of why the account is or is not sending (the daily
    report's idle minutes and the health check read these)."""
    message, reason = _claim_for_account(name, now)
    account = OutreachAccount.objects.filter(name=clean_account_name(name)).first()
    if account is not None:
        note_state(account, "sent" if message is not None else (reason or "empty"))
    return message, reason


def last_limit(account: OutreachAccount) -> datetime | None:
    return account.events.filter(code__in=LIMIT_CODES).order_by("-created_at").values_list("created_at", flat=True).first()


def first_dm_from(account: OutreachAccount) -> datetime | None:
    """When this account may send cold first messages again: None for a cold-DM account or a fresh one whose last
    flood or limit is CLEAN_DAYS old (it may now)."""
    if account.name in COLD_DM_ACCOUNTS:
        return None
    last = last_limit(account)
    if last is None:
        return None
    return last + CLEAN_DAYS


def reply_only(account: OutreachAccount, now: datetime) -> bool:
    """No first messages from this account: its first-message job is off (a person or the 3-flood rule), or (F3) it is
    a fresh account whose last flood or limit is under CLEAN_DAYS old."""
    if not account.job_first_messages:
        return True
    if account.name in COLD_DM_ACCOUNTS:
        return False
    since = first_dm_from(account)
    return since is not None and since > now


def note_role(account: OutreachAccount, now: datetime) -> str:
    """Log each flip between «reply_only» and «first_dm» as a ROLE event (F3 rule 5)."""
    role = "reply_only" if reply_only(account, now) else "first_dm"
    last = account.events.filter(code=ROLE).order_by("-created_at").values_list("detail", flat=True).first()
    if last != role:
        _log(account, ROLE, role)
    return role


def end_of_local_day(now: datetime) -> datetime:
    """Midnight at the end of today, Toronto time: a flood ends that account's first messages for the day (F2)."""
    from zoneinfo import ZoneInfo

    local = now.astimezone(ZoneInfo("America/Toronto"))
    return (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def note_state(account: OutreachAccount, state: str) -> None:
    last = account.events.filter(code=STATE).values_list("detail", flat=True).first()
    if last != state:
        _log(account, STATE, state)


def _claim_for_account(name, now: datetime | None = None) -> tuple[OutreachMessage | None, str]:
    """Claim the next message for `name`. An unknown name is registered (switched on) so it shows in the admin."""
    now = now or timezone.now()
    name = clean_account_name(name)
    if not ACCOUNT_NAME.fullmatch(name):
        return None, "bad_account"
    with transaction.atomic():
        OutreachAccount.objects.get_or_create(name=name)
        account = OutreachAccount.objects.select_for_update().get(name=name)
        from outreach.videos import claim_video

        apply_flood_streak(account)
        gate = account_gate(account, now, video=True)
        if gate:
            return None, gate
        video = claim_video(account, now) if account.job_replies else None
        if video is not None:
            # A video answers someone who wrote to us: it keeps the account's daily count but not its pace.
            return video, ""
        gate = account_gate(account, now)
        if gate:
            return None, gate

        cold = note_role(account, now) == "first_dm"
        group_first = False
        if cold:
            from adminyar.adgroups.plan import has_due

            # Agent priority (Mohammad 2026-12-18): a due group send comes before any first DM. The account still
            # answers its own chats; cold first messages wait until no group forward is due for it.
            group_first = has_due(account.name, now)
            cold = not group_first
        message, reason = claim_next_message(
            now,
            account=account,
            other_ready=lambda other: not account_gate(other, now) and not reply_only(other, now),
            first_contact=cold,
        )
        if message is None:
            return None, ("group_first" if group_first and reason == "empty" else reason)
        message.account = account
        message.save(update_fields=["account", "updated_at"])
        account.last_sent_at = now
        account.next_send_at = now + next_pause(account)
        account.save(update_fields=["last_sent_at", "next_send_at"])
        return message, ""


def _log(account: OutreachAccount, code: str, detail: str = "") -> None:
    OutreachAccountEvent.objects.create(account=account, code=code[:64], detail=detail[:300])


def _pause(account: OutreachAccount, until: datetime, reason: str) -> None:
    if not account.paused_until or account.paused_until < until:
        account.paused_until = until
        account.pause_reason = reason[:64]
        account.save(update_fields=["paused_until", "pause_reason"])


FREE_FLOOD_HOLD = timedelta(hours=1)
MORNING_HOUR = 10


def _hold_end(account: OutreachAccount, now: datetime, until: datetime) -> datetime:
    """An account set to hold until the next morning waits until 10:00 Toronto the next day, or the given end if later."""
    if not account.flood_hold_next_morning:
        return until
    from zoneinfo import ZoneInfo

    local = now.astimezone(ZoneInfo("America/Toronto"))
    morning = (local + timedelta(days=1)).replace(hour=MORNING_HOUR, minute=0, second=0, microsecond=0)
    return max(until, morning)


def record_peer_flood(account: OutreachAccount, now: datetime, spambot: str = "") -> None:
    """Telegram returned PeerFloodError. @SpamBot (asked by the worker right away) decides what it means:
    "free": the account has no limit, only that one recipient refused; no pause. "until=<time>": paused until then.
    Anything else: 48 hours. Two real limits in 7 days switch the account off. (2026-11-08: three accounts were paused
    48 hours on one recipient while SpamBot said all three were free.)"""
    status = (spambot or "").removeprefix("spambot:")
    if status == "free":
        # Telegram refuses strangers for a while although SpamBot shows no limit: first messages wait one hour,
        # replies in open chats go on (Mohammad, 2026-11-08, option B).
        _log(account, "PEER_FLOOD_FREE", "SpamBot: no limits")
        # F2: the rest of the day, not one hour (Mohammad, 2026-11-17).
        _pause(account, _hold_end(account, now, max(now + FREE_FLOOD_HOLD, end_of_local_day(now))), "PEER_FLOOD_FREE")
        tell_mohammad(f"FYI outreach: {account.name} موقع پیام اول PEER_FLOOD گرفت؛ SpamBot گفت محدودیتی نداره. پیام‌های اول این اکانت تا آخر امروز صبر می‌کنن (تا {account.paused_until:%m-%d %H:%M} UTC)، جواب چت‌ها ادامه داره.")
        apply_flood_streak(account)
        return
    until = now + PEER_FLOOD_PAUSE
    if status.startswith("until="):
        try:
            until = datetime.fromisoformat(status.removeprefix("until="))
        except ValueError:
            pass
    _log(account, PEER_FLOOD, status)
    _pause(account, _hold_end(account, now, max(until, end_of_local_day(now))), PEER_FLOOD)
    floods = OutreachAccountEvent.objects.filter(account=account, code=PEER_FLOOD, created_at__gte=now - FLOOD_WINDOW)
    if floods.count() >= 2:
        account.enabled = False
        account.save(update_fields=["enabled"])
        tell_mohammad(f"⚠️ اکانت {account.name} در ۷ روز دو بار محدودیت واقعی PEER_FLOOD گرفت و خاموش شد (SpamBot: {status or 'نامعلوم'}).")
    else:
        tell_mohammad(f"⚠️ اکانت {account.name} محدودیت موقت PEER_FLOOD داره تا {until:%m-%d %H:%M} UTC (SpamBot: {status or 'نامعلوم'}). بن نیست.")
    apply_flood_streak(account)
    _stop_if_none_can_send(now)


def record_flood_wait(account: OutreachAccount, seconds: int, now: datetime, *, first_dm: bool = False) -> None:
    """A FloodWait on a first message ends that account's first messages for the day (F2); on a reply it waits only the
    seconds Telegram asked for."""
    _log(account, FLOOD_WAIT, str(seconds))
    until = now + timedelta(seconds=int(seconds))
    _pause(account, max(until, end_of_local_day(now)) if first_dm else until, FLOOD_WAIT)
    _stop_if_none_can_send(now)


def _stop_if_none_can_send(now: datetime) -> None:
    """Every switched-on, logged-in account is paused: an FYI only. No global stop, because each pause ends by itself and a
    global stop does not, so sending stayed off for two days after the pauses ended (2026-11-06 to 11-08)."""
    usable = OutreachAccount.objects.filter(enabled=True, session_ok=True)
    if not usable.exclude(paused_until__gt=now).exists():
        tell_mohammad("FYI outreach: همه‌ی اکانت‌ها فعلاً محدودند؛ هر کدوم بعد از پایان محدودیتش خودش دوباره می‌فرسته.")


# Only these mean Telegram banned or dropped the account (operating plan v1); everything else is a pause or a login.
BAN_ERRORS = {"UserDeactivatedBanError", "UserDeactivatedError", "AuthKeyUnregisteredError"}


def record_session_invalid(account: OutreachAccount, error: str = "") -> None:
    if not account.session_ok:
        return
    _log(account, SESSION_INVALID, error)
    account.session_ok = False
    account.save(update_fields=["session_ok"])
    if error in BAN_ERRORS:
        tell_mohammad(f"⛔ اکانت {account.name} از طرف تلگرام بن شد ({error}). تا ورود دوباره چیزی نمی‌فرسته.")
    else:
        tell_mohammad(f"⚠️ ورود اکانت {account.name} باطل شد ({error or 'session'}) و این اکانت متوقف است. کد ورود را فقط خودت می‌زنی.")


SPAMBOT_ASK = "SPAMBOT_ASK"
SPAMBOT = "SPAMBOT"


def ask_spambot(account: OutreachAccount) -> None:
    """The worker asks @SpamBot for this account at its next heartbeat, from the account's own live session (no second
    login on the same session). Used before an account that was off sends again (Mohammad, 2026-11-12)."""
    _log(account, SPAMBOT_ASK)


def spambot_due(name) -> bool:
    """An ask is waiting: the newest SPAMBOT_ASK is newer than the newest SPAMBOT answer."""
    account = OutreachAccount.objects.filter(name=clean_account_name(name)).first()
    if account is None:
        return False
    last = account.events.filter(code__in=[SPAMBOT_ASK, SPAMBOT]).values_list("code", flat=True).first()
    return last == SPAMBOT_ASK


def record_spambot(name, status: str) -> None:
    """The worker's answer: "free", "until=<ISO>", "limited" or "unknown"."""
    account = OutreachAccount.objects.filter(name=clean_account_name(name)).first()
    if account is None:
        return
    _log(account, SPAMBOT, str(status or "unknown")[:300])
    tell_mohammad(f"FYI outreach: SpamBot برای {account.name}: {status or 'unknown'}.")


def record_account_heartbeat(name, now: datetime | None = None) -> None:
    name = clean_account_name(name)
    if ACCOUNT_NAME.fullmatch(name):
        OutreachAccount.objects.filter(name=name).update(last_heartbeat_at=now or timezone.now())
