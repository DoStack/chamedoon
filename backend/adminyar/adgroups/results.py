"""What the worker reports -> ForwardLog and the stop rules of the ad lane.

Stop rules (brief 2026-12-17, automatic, no one asked):
- forward deleted, or monis banned in the group -> that group stops, reason stored, no retry from another account
- monis cannot write / is muted / is not in the group -> that account is marked blocked for the group; sara or saeid forward there
  the same day (1 a day each); the group stops only when every account is blocked (2026-12-18)
- the group refuses a media kind (videos, photos, text) -> the same day another post kind without it; the group remembers
- monis hits PEER_FLOOD / FLOOD_WAIT / SpamBot -> every ad forward stops for 72 h (DM work keeps its own rules; the ad lane
  never uses the first-message cap)
- 3 groups stopped inside 7 days -> the whole lane pauses 7 days
- Telegram protects our channel posts (no forwarding) -> the lane stops, reason stored
- Mohammad is told only when monis is logged out or the lane has been stopped 24 h
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from django.utils import timezone

from adminyar import forwards
from adminyar.adgroups import ACCOUNT, FALLBACK_ACCOUNTS
from adminyar.models import AdForward, AdForwardStatus, AdLaneState, ForwardLog, TargetGroup

ACCOUNT_STOP = timedelta(hours=72)
LANE_PAUSE = timedelta(days=7)
STOP_LIMIT, STOP_WINDOW = 3, timedelta(days=7)
TELL_AFTER = timedelta(hours=24)
RETRY_SLOW_MODE = 3600
MAX_TRIES = 4  # attempts in one day for one group (the row is reused, so a day never sends twice)
ACCOUNT_FAILS = ("cannot_write", "muted", "not_member", "banned")  # this account cannot use the group: another member account may

# worker error codes (the same words outreach_worker/groups.py uses)
GROUP_STOPS = {"banned": "monis banned in the group", "cannot_write": "monis cannot write in the group", "muted": "monis muted or restricted in the group",
               "not_member": "monis is not in the group any more", "gone": "the forward was deleted", "not_found": "the group does not exist any more"}
HARD_STOPS = ("gone", "not_found")  # the group is lost for every account: no fallback (a ban only loses that account, 2026-12-18)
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
    group.ad_blocked = {}  # a person looked at it: every account may try again
    group.save(update_fields=["ad_status", "ad_stop_reason", "ad_stopped_at", "ad_blocked"])


def pause_lane(reason: str, now: datetime, length: timedelta) -> None:
    state = AdLaneState.load()
    state.paused_until, state.stop_reason = now + length, reason[:160]
    state.stopped_since = state.stopped_since or now
    state.save(update_fields=["paused_until", "stop_reason", "stopped_since"])


def stop_account(reason: str, now: datetime, length: timedelta = ACCOUNT_STOP, account: str = ACCOUNT) -> None:
    """The lane account stops in the lane state; sara / saeid (fallback) stop in their outreach account, so every other lane of theirs
    sees the same pause."""
    if account in FALLBACK_ACCOUNTS:
        from outreach.models import OutreachAccount

        row = OutreachAccount.objects.filter(name=account).first()
        if row is not None:
            row.paused_until, row.pause_reason = max(row.paused_until or now, now + length), "ad_lane_stop"
            row.save(update_fields=["paused_until", "pause_reason"])
        return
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


def retry_class(error: str) -> str:
    """"media" (the group refuses a media kind), "account" (this account cannot write there), "busy" (waiting for a free account or post;
    tried again every tick while the day lasts), "" (final)."""
    text = (error or "").strip()
    if code_of(text) in ("media_forbidden", "source_gone") or re.fullmatch(r"worker_error:ChatSend\w+?ForbiddenError", text):
        return "media"
    if code_of(text) in ACCOUNT_FAILS:
        return "account"
    if code_of(text) in ACCOUNT_STOPS:
        return "busy"  # the account is on hold: the same day goes to another member, or waits for one
    if text.lower().startswith(("no account", "no post")):
        return "busy"
    return ""


def media_of(error: str) -> set[str]:
    from adminyar.adgroups import plan

    text = (error or "").strip()
    found = re.fullmatch(r"worker_error:ChatSend(\w+?)ForbiddenError", text)
    word = found.group(1).lower() if found else text.split(":", 1)[1].strip().lower() if ":" in text else ""
    return set(plan.MEDIA_WORDS.get(word, set()))


def _note_try(plan: AdForward, now: datetime, error: str) -> None:
    plan.tries = [*(plan.tries or []), {"account": plan.account, "kind": plan.kind, "at": f"{now:%Y-%m-%d %H:%M}", "error": (error or "")[:80]}]


def absorb(plan: AdForward, now: datetime, fresh: bool = False) -> None:
    """Learn from a failed attempt: the media the group refuses, the account that cannot write there. `fresh`: the worker has just
    reported it. Otherwise it is an older failure (reported before this rule existed) and is read only once."""
    if not fresh and plan.tries and plan.tries[-1].get("error") == (plan.error or "")[:80]:
        return
    cls = retry_class(plan.error)
    if cls not in ("media", "account"):
        return
    _note_try(plan, now, plan.error)
    group = plan.group
    if cls == "media":
        refused = set(group.ad_refused or []) | media_of(plan.error)
        group.ad_refused = sorted(refused)
        group.save(update_fields=["ad_refused"])
    else:
        mark_account(group, plan.account, code_of(plan.error), now)
    plan.save(update_fields=["tries"])


def mark_account(group: TargetGroup, account: str, code: str, now: datetime) -> None:
    """This account cannot use this group: blocked for BLOCK_DAYS (banned: for good, the member row says so)."""
    from adminyar.adgroups import plan as pl
    from adminyar.models import AdMember
    from outreach.models import OutreachAccount

    row = OutreachAccount.objects.filter(name=account).first()
    if code == "banned" and row is not None and pl.group_post_held(row, now):
        return  # a held account is refused everywhere by Telegram (USER_BANNED_IN_CHANNEL): that says nothing about this group
    if code == "banned" and row is not None and row.paused_until and row.paused_until > now and (row.pause_reason or "") in pl.DM_ONLY_HOLDS:
        # a DM-limited account that is now refused in a group: the account is restricted, not this group. Stop its group sends for the day.
        stop_account(f"{account} refused in a group while DM-limited ({now:%Y-%m-%d}): ad forwards stop for the day", now,
                     pl.toronto_day_range(now)[1] - now, account=account)
        return
    blocked = dict(group.ad_blocked or {})
    blocked[account] = f"{now:%Y-%m-%d}:{code.replace('_', ' ')}"
    group.ad_blocked = blocked
    group.save(update_fields=["ad_blocked"])
    if code == "banned":
        AdMember.objects.update_or_create(group=group, account=account, defaults={"state": "banned", "can_write": False, "error": "banned in the group"})
    elif code in ("not_member", "muted", "cannot_write"):
        AdMember.objects.filter(group=group, account=account, state="member").update(can_write=False, state="left" if code == "not_member" else "no_write", error=code)


def place(plan: AdForward, now: datetime, taken: list | None = None, planned: dict | None = None) -> str:
    """Put this group's day row back to PENDING with the next kind / account that can still send today. "" when done, else why not.
    The row is reused (one per group and day), so this can never make a second forward."""
    from adminyar.adgroups import plan as pl

    group, state = plan.group, AdLaneState.load()
    if plan.status in (AdForwardStatus.SENT, AdForwardStatus.CLAIMED, AdForwardStatus.PENDING):
        return "already " + plan.status  # never a second forward for the same group and day
    if not group.ad_allowed or group.ad_status != "active":
        return "group not active"
    local, day, _start, end = pl.day_window(group, now)
    if plan.day != day or local >= end - pl.LATE_PLAN:
        return "day over"
    if len(plan.tries or []) >= MAX_TRIES:
        return "too many tries today"
    account, why = pl.pick_account(group, state, now, plan)
    if not account:
        if pl.all_blocked(group, state, now):
            stop_group(group, f"no account can write in the group: {pl.block_note(group, now)}", now)
            return "all accounts blocked"
        plan.skips = pl.account_report(group, state, now, plan)
        plan.save(update_fields=["skips"])
        return f"no account: {why}"[:160]
    tried = {t.get("kind") for t in plan.tries or [] if retry_class(str(t.get("error", ""))) == "media" or str(t.get("error", "")).startswith("source_gone")}
    kind, ids = pl._kind_for(group, state, now, day, (planned or {}).get(day, []), frozenset(tried))
    if not kind:
        refused = "/".join(pl.refused_media(group)) or "the tried kinds"
        return f"no post without {refused}"[:160]
    if taken is None:
        taken = [(r.due_at, r.channel_id) for r in AdForward.objects.filter(due_at__gte=now - timedelta(hours=12), due_at__lte=now + timedelta(hours=36))
                 .exclude(status__in=[AdForwardStatus.CANCELLED, AdForwardStatus.FAILED]).exclude(pk=plan.pk)]
    at = pl.find_slot(now + timedelta(minutes=2), group.channel_id, taken, end) or now + timedelta(minutes=2)
    plan.kind, plan.message_ids, plan.account, plan.due_at = kind, ids, account, at
    plan.status, plan.error, plan.claimed_at, plan.done_at = AdForwardStatus.PENDING, "", None, None
    plan.save(update_fields=["kind", "message_ids", "account", "due_at", "status", "error", "claimed_at", "done_at"])
    taken.append((at, group.channel_id))
    if planned is not None:
        planned.setdefault(day, []).append((pl.scope(group.channel), kind))
    return ""


def revive(plan: AdForward, now: datetime, taken: list | None = None, planned: dict | None = None, fresh: bool = False) -> bool:
    """A lost day, back into the plan while the group's window is open: a hold that ended, a group resumed, a failure that has
    another way (other kind, other account). Only ever the same (group, day) row. True when it is waiting again."""
    if plan.status == AdForwardStatus.FAILED:
        absorb(plan, now, fresh)
    why = place(plan, now, taken, planned)
    if why == "":
        return True
    if plan.status == AdForwardStatus.FAILED and why != "group not active" and plan.error != why and retry_class(plan.error) != "":
        plan.error = why
        plan.save(update_fields=["error"])
    return False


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
        _note_try(plan, now, "")
        plan.status, plan.forward, plan.group_message_id, plan.error = AdForwardStatus.SENT, log, int(message_id), ""
        plan.save(update_fields=["status", "forward", "group_message_id", "error", "done_at", "tries"])
        if plan.group.ad_account != plan.account:
            plan.group.ad_account = plan.account
            plan.group.save(update_fields=["ad_account"])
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
    who = plan.account
    cls = retry_class(plan.error)
    if code in HARD_STOPS:
        stop_group(plan.group, f"{GROUP_STOPS[code].replace('monis', who or ACCOUNT, 1)} ({now:%Y-%m-%d})", now)
    elif cls in ("media", "account"):
        # the group (or this account in it) cannot take this post: same day, another kind / another account. Never from an account that is stopped.
        revive(plan, now, fresh=True)
    elif code in ACCOUNT_STOPS:
        stop_account(f"{who} hit {code} ({now:%Y-%m-%d}): ad forwards stop 72 h", now, account=who)
        revive(plan, now)  # the same day goes to the next member account; the held one is never forced
    elif code in LOGGED_OUT:
        stop_account(f"{who} is logged out", now, timedelta(days=30), account=who)
        _tell(f"چمدونِ خانه، گروه‌های تبلیغ: {who} از حساب خارج شده، فوروارد متوقف شد.")
    elif code in PROTECTED:
        pause_lane("Telegram blocks forwarding from our channel", now, timedelta(days=30))
    return plan


# --- checks of forwards already sent ------------------------------------------------
def due_checks(now: datetime | None = None, account: str = ACCOUNT) -> list[tuple[ForwardLog, str]]:
    """(forward, "1h" | "24h" | "72h") that this account's worker should look at now: sent by the lane from this account, not yet checked at
    that age. A copy already found gone is not looked at again (its gone_at says when)."""
    now = now or timezone.now()
    rows = ForwardLog.objects.filter(source="ad", account=account, posted_at__gte=now - timedelta(hours=96)).select_related("group", "channel").order_by("posted_at")
    out = []
    for row in rows:
        age = now - row.posted_at
        if row.checked_at and now - row.checked_at < timedelta(minutes=30):
            continue
        if row.stay_1h is None and age >= timedelta(hours=1) and age < timedelta(hours=12):
            out.append((row, "1h"))
        elif row.views_24h is None and timedelta(hours=24) <= age < timedelta(hours=72):
            out.append((row, "24h"))
        elif row.stay_72h is None and row.alive is not False and timedelta(hours=72) <= age < timedelta(hours=96):
            out.append((row, "72h"))
    return out[:5]


def report_check(row: ForwardLog, when: str, *, alive: bool, views: int | None = None, reactions: int | None = None, replies: int | None = None,
                 now: datetime | None = None) -> None:
    """Worker's look at the forwarded copy. Gone -> the group stops (rule: forward deleted)."""
    now = now or timezone.now()
    update: dict = {"checked_at": now, "check_note": "" if alive else "gone"}
    if when in ("1h", "24h", "72h"):
        update[f"stay_{when}"] = alive
    if not alive and row.gone_at is None:
        update["gone_at"] = now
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
    """The worker could not read the group. Gone for good -> the group stops. Banned / muted / not in it -> only that account is marked;
    the group stops when no member account is left. Anything else is looked at again in 30 min."""
    from adminyar.adgroups import plan as pl

    now = now or timezone.now()
    ForwardLog.objects.filter(pk=row.pk).update(checked_at=now, check_note=(error or "")[:120])
    code = code_of(error)
    if code == "not_found":
        stop_group(row.group, f"{GROUP_STOPS[code]} ({now:%Y-%m-%d})", now)
    elif code in ("banned", "not_member", "cannot_write", "muted"):
        mark_account(row.group, row.account or ACCOUNT, code, now)
        if pl.all_blocked(row.group, AdLaneState.load(), now):
            stop_group(row.group, f"no account can write in the group: {pl.block_note(row.group, now)} ({now:%Y-%m-%d})", now)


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
