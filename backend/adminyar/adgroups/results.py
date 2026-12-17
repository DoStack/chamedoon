"""What the worker reports -> ForwardLog and the stop rules of the ad lane.

Stop rules (brief 2026-12-17, automatic, no one asked):
- forward deleted, or monis removed/banned/muted in the group -> that group stops, reason stored, no retry from another account
- monis hits PEER_FLOOD / FLOOD_WAIT / SpamBot -> every ad forward stops for 72 h (DM work keeps its own rules; the ad lane
  never uses the first-message cap)
- 3 groups stopped inside 7 days -> the whole lane pauses 7 days
- Telegram protects our channel posts (no forwarding) -> the lane stops, reason stored
- Mohammad is told only when monis is logged out or the lane has been stopped 24 h
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.utils import timezone

from adminyar import forwards
from adminyar.adgroups import ACCOUNT
from adminyar.models import AdForward, AdForwardStatus, AdLaneState, ForwardLog, TargetGroup

ACCOUNT_STOP = timedelta(hours=72)
LANE_PAUSE = timedelta(days=7)
STOP_LIMIT, STOP_WINDOW = 3, timedelta(days=7)
TELL_AFTER = timedelta(hours=24)
RETRY_SLOW_MODE = 3600

# worker error codes (the same words outreach_worker/groups.py uses)
GROUP_STOPS = {"banned": "monis banned in the group", "cannot_write": "monis cannot write in the group", "muted": "monis muted or restricted in the group",
               "not_member": "monis is not in the group any more", "gone": "the forward was deleted", "not_found": "the group does not exist any more"}
ACCOUNT_STOPS = ("flood", "peer_flood", "spambot")
LOGGED_OUT = ("session_invalid", "logged_out")
PROTECTED = ("protected_source",)


def _tell(text: str) -> None:
    try:
        from outreach.notify import tell_mohammad

        tell_mohammad(text)
    except Exception:  # noqa: BLE001 - a failed message never stops a stop rule
        pass


def stop_group(group: TargetGroup, reason: str, now: datetime | None = None) -> None:
    """This group gets no forward until someone resumes it. 3 stops in 7 days pause the lane."""
    now = now or timezone.now()
    group.ad_status, group.ad_stop_reason, group.ad_stopped_at = "stopped", reason[:160], now
    group.save(update_fields=["ad_status", "ad_stop_reason", "ad_stopped_at"])
    AdForward.objects.filter(group=group, status=AdForwardStatus.PENDING).update(status=AdForwardStatus.CANCELLED, error="group stopped")
    stopped = TargetGroup.objects.filter(ad_allowed=True, ad_status="stopped", ad_stopped_at__gte=now - STOP_WINDOW).count()
    if stopped >= STOP_LIMIT:
        pause_lane(f"{stopped} groups stopped in 7 days", now, LANE_PAUSE)


def resume_group(group: TargetGroup) -> None:
    group.ad_status, group.ad_stop_reason, group.ad_stopped_at = "active", "", None
    group.save(update_fields=["ad_status", "ad_stop_reason", "ad_stopped_at"])


def pause_lane(reason: str, now: datetime, length: timedelta) -> None:
    state = AdLaneState.load()
    state.paused_until, state.stop_reason = now + length, reason[:160]
    state.stopped_since = state.stopped_since or now
    state.save(update_fields=["paused_until", "stop_reason", "stopped_since"])


def stop_account(reason: str, now: datetime, length: timedelta = ACCOUNT_STOP) -> None:
    state = AdLaneState.load()
    state.account_stop_until, state.stop_reason = now + length, reason[:160]
    state.stopped_since = state.stopped_since or now
    state.save(update_fields=["account_stop_until", "stop_reason", "stopped_since"])


def resume_lane() -> None:
    state = AdLaneState.load()
    state.paused_until = state.account_stop_until = state.stopped_since = None
    state.stop_reason = ""
    state.save(update_fields=["paused_until", "account_stop_until", "stopped_since", "stop_reason"])


def code_of(error: str) -> str:
    """"flood:FloodWaitError:420" -> "flood"; "slow_mode:30" -> "slow_mode"."""
    return (error or "").split(":", 1)[0].strip().lower()


def report_forward(plan: AdForward, *, ok: bool, message_id: int | None = None, error: str = "", now: datetime | None = None) -> AdForward:
    """The worker's answer for a claimed forward."""
    now = now or timezone.now()
    if plan.status not in (AdForwardStatus.CLAIMED, AdForwardStatus.PENDING):
        return plan  # a late answer for something already settled
    plan.done_at = now
    if ok and message_id:
        log, _ = forwards.record_forward(plan.group, int(message_id), None, source="ad", account=plan.account, posted_at=now, channel=plan.channel,
                                         channel_message_id=(plan.message_ids or [None])[0])
        log.kind = plan.kind
        log.save(update_fields=["kind"])
        plan.status, plan.forward, plan.group_message_id, plan.error = AdForwardStatus.SENT, log, int(message_id), ""
        plan.save(update_fields=["status", "forward", "group_message_id", "error", "done_at"])
        return plan
    code = code_of(error)
    plan.error_prev, plan.error = plan.error, (error or "unknown")[:160]
    if code == "slow_mode" and "retried" not in plan.error_prev and plan.due_at.date() == now.date():
        seconds = int((error.split(":", 1) + ["0"])[1] or 0) if ":" in error else 0
        plan.status, plan.due_at, plan.done_at, plan.claimed_at = AdForwardStatus.PENDING, now + timedelta(seconds=seconds + 120), None, None
        plan.error = "slow mode, retried once"
        plan.save(update_fields=["status", "due_at", "done_at", "claimed_at", "error"])
        return plan
    plan.status = AdForwardStatus.FAILED
    plan.save(update_fields=["status", "error", "done_at"])
    if code in GROUP_STOPS:
        stop_group(plan.group, f"{GROUP_STOPS[code]} ({now:%Y-%m-%d})", now)
    elif code in ACCOUNT_STOPS:
        stop_account(f"{ACCOUNT} hit {code} ({now:%Y-%m-%d}): ad forwards stop 72 h", now)
    elif code in LOGGED_OUT:
        stop_account(f"{ACCOUNT} is logged out", now, timedelta(days=30))
        _tell(f"چمدونِ خانه، گروه‌های تبلیغ: {ACCOUNT} از حساب خارج شده، فوروارد متوقف شد.")
    elif code in PROTECTED:
        pause_lane("Telegram blocks forwarding from our channel", now, timedelta(days=30))
    return plan


# --- checks of forwards already sent ------------------------------------------------
def due_checks(now: datetime | None = None) -> list[tuple[ForwardLog, str]]:
    """(forward, "1h" | "24h") that monis' worker should look at now: sent by the lane, not yet checked at that age."""
    now = now or timezone.now()
    rows = ForwardLog.objects.filter(source="ad", posted_at__gte=now - timedelta(days=3)).select_related("group", "channel").order_by("posted_at")
    out = []
    for row in rows:
        age = now - row.posted_at
        if row.checked_at and now - row.checked_at < timedelta(minutes=30):
            continue
        if row.stay_1h is None and age >= timedelta(hours=1) and age < timedelta(hours=12):
            out.append((row, "1h"))
        elif row.views_24h is None and age >= timedelta(hours=24):
            out.append((row, "24h"))
    return out[:5]


def report_check(row: ForwardLog, when: str, *, alive: bool, views: int | None = None, reactions: int | None = None, replies: int | None = None,
                 now: datetime | None = None) -> None:
    """Worker's look at the forwarded copy. Gone -> the group stops (rule: forward deleted)."""
    now = now or timezone.now()
    update: dict = {"checked_at": now, "check_note": "" if alive else "gone"}
    if when == "1h":
        update["stay_1h"] = alive
    if alive:
        update["alive"] = True
        if reactions is not None:
            update["reactions"] = reactions
        if replies is not None:
            update["replies"] = replies
        if views is not None:
            if row.views_start is None:
                update["views_start"], update["views_start_at"] = views, now
            if when == "24h":
                update["views_24h"] = views
    else:
        update["alive"] = False
        if when == "24h":
            update["views_24h"] = row.views_start  # a deleted copy gained nothing; closes the check
    ForwardLog.objects.filter(pk=row.pk).update(**update)
    if not alive:
        stop_group(row.group, f"the forward was deleted ({now:%Y-%m-%d})", now)


def report_check_error(row: ForwardLog, error: str, now: datetime | None = None) -> None:
    """The worker could not read the group. Removed/banned -> the group stops; anything else is looked at again in 30 min."""
    now = now or timezone.now()
    ForwardLog.objects.filter(pk=row.pk).update(checked_at=now, check_note=(error or "")[:120])
    if code_of(error) in ("banned", "not_member", "not_found", "cannot_write", "muted"):
        stop_group(row.group, f"{GROUP_STOPS.get(code_of(error), error)} ({now:%Y-%m-%d})", now)


def watch(now: datetime | None = None) -> str:
    """Run every few minutes: a lane that has been stopped for 24 h tells Mohammad once a day. Returns what it did."""
    now = now or timezone.now()
    state = AdLaneState.load()
    if not state.enabled or not state.stopped_since:
        return ""
    stopped = (state.paused_until and state.paused_until > now) or (state.account_stop_until and state.account_stop_until > now)
    if not stopped:
        state.stopped_since = None
        state.save(update_fields=["stopped_since"])
        return "cleared"
    if now - state.stopped_since >= TELL_AFTER and (not state.told_at or now - state.told_at >= TELL_AFTER):
        _tell(f"چمدونِ خانه، گروه‌های تبلیغ: بیش از ۲۴ ساعت متوقف است. دلیل: {state.stop_reason or '-'}")
        state.told_at = now
        state.save(update_fields=["told_at"])
        return "told"
    return ""
