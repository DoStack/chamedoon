"""Actions of the Outreach console (Pulse pages: Overview, Agents, Messages, Groups, Posts).

Pulse only reads. Every button posts to `config.console_views.act`, which checks the admin's session, the pass on the
form and the permission below, then calls `run` here. Each action calls the same function the Django admin calls, so
the same checks apply, and each leaves a trace of who did it and when: an account or group event where the model has
one, otherwise a Django admin log entry.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone

from outreach.accounts import JOB_FIELDS, TRACKED_FIELDS, log_change
from outreach.models import (
    ConversationState,
    OutreachAccount,
    OutreachConversation,
    OutreachGroup,
    OutreachGroupAction,
    OutreachMessage,
    OutreachSettings,
    OutreachState,
)
from outreach.queue import approve_messages, hold_messages, skip_messages

BOOL_FIELDS = ("enabled", "flood_hold_next_morning", *JOB_FIELDS)
INT_FIELDS = tuple(name for name in TRACKED_FIELDS if name not in BOOL_FIELDS)
MAX_INT = 10_000
MAX_PAUSE_HOURS = 24 * 14
SWITCHES = ("outreach", "dms", "groups", "posts", "ads", "scout")


class ConsoleError(Exception):
    """A refused or impossible action. `code` is a short fixed word the page turns into a sentence."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class Result:
    changed: int
    note: str = ""


# action -> permission the admin needs (superusers pass every check)
PERMS = {
    "account_set": "outreach.change_outreachaccount",
    "account_pause": "outreach.change_outreachaccount",
    "account_resume": "outreach.change_outreachaccount",
    "message_skip": "outreach.change_outreachmessage",
    "message_hold": "outreach.change_outreachmessage",
    "message_send_now": "outreach.change_outreachmessage",
    "chat_take": "outreach.change_outreachconversation",
    "chat_give_back": "outreach.change_outreachconversation",
    "group_stop": "outreach.change_outreachgroup",
    "group_allow": "outreach.change_outreachgroup",
    "group_drop": "outreach.change_outreachgroup",
    "adgroup_stop": "adminyar.change_targetgroup",
    "adgroup_resume": "adminyar.change_targetgroup",
    "adgroup_allowed": "adminyar.change_targetgroup",
    "post_stop": "home.change_homefeedpost",
    "post_skip": "home.change_homefeedpost",
    "post_again": "home.change_homefeedpost",
    "forward_stop": "adminyar.change_adforward",
    "source_stop": "outreach.change_sourcecandidate",
    "source_allow": "outreach.change_sourcecandidate",
    "source_off": "outreach.change_sourcecandidate",
    "scout_set": "outreach.change_outreachsettings",
    "eval_label": "evaluator.add_label",
    "eval_stop": "evaluator.change_change",
    "switch": "outreach.change_outreachsettings",  # plus the switch's own permission, see SWITCH_PERMS
}
SWITCH_PERMS = {
    "outreach": "outreach.change_outreachstate",
    "dms": "outreach.change_outreachsettings",
    "groups": "outreach.change_outreachsettings",
    "posts": "home.change_homesettings",
    "ads": "adminyar.change_adlanestate",
    "scout": "outreach.change_outreachsettings",
}


def allowed(user, action: str, target: str = "") -> bool:
    perm = PERMS.get(action)
    if perm is None or not (user and user.is_authenticated and user.is_active and user.is_staff):
        return False
    if action == "switch":
        return bool(user.has_perm(SWITCH_PERMS.get(target, perm)))
    return bool(user.has_perm(perm))


def _who(user) -> str:
    return (user.get_username() or "admin")[:64]


def _audit(user, obj, text: str) -> None:
    """Who did what to which row, in the Django admin log (for rows with no event table of their own)."""
    LogEntry.objects.create(
        user_id=user.pk,
        content_type=ContentType.objects.get_for_model(obj),
        object_id=str(obj.pk),
        object_repr=str(obj)[:200],
        action_flag=CHANGE,
        change_message=f"Outreach console: {text}"[:1000],
    )


def _get(model, target: str):
    if not str(target).isdigit():
        raise ConsoleError("bad_target")
    found = model.objects.filter(pk=int(target)).first()
    if found is None:
        raise ConsoleError("not_found")
    return found


def _get_account(target: str):
    """An account by name (what the Pulse pages send) or by id."""
    if not str(target).isdigit():
        found = OutreachAccount.objects.filter(name=str(target)).first()
        if found is None:
            raise ConsoleError("bad_target")
        return found
    return _get(OutreachAccount, target)


def _why(params: dict, *, required: bool) -> str:
    why = " ".join(str(params.get("why", "")).split())[:120]
    if required and not why:
        raise ConsoleError("why_required")
    return why


# ---------------------------------------------------------------- agents (accounts)


def account_set(user, target: str, params: dict) -> Result:
    """Switch an account or one of its jobs on or off, or set a cap. Same log as the admin form: field, old, new, why."""
    account = _get_account(target)
    field = str(params.get("field", ""))
    if field not in TRACKED_FIELDS:
        raise ConsoleError("bad_field")
    why = _why(params, required=True)
    raw = str(params.get("value", "")).strip().lower()
    if field in BOOL_FIELDS:
        if raw not in {"on", "off"}:
            raise ConsoleError("bad_value")
        new = raw == "on"
    else:
        model_field = OutreachAccount._meta.get_field(field)
        if raw == "" and model_field.null:
            new = None
        elif raw.isdigit() and int(raw) <= MAX_INT:
            new = int(raw)
        else:
            raise ConsoleError("bad_value")
    old = getattr(account, field)
    if old == new:
        return Result(0, "same")
    setattr(account, field, new)
    account.save(update_fields=[field])
    log_change(account, field, old, new, actor=f"{_who(user)} (console)", why=why)
    return Result(1)


def account_pause(user, target: str, params: dict) -> Result:
    account = _get_account(target)
    raw = str(params.get("hours", "")).strip()
    if not raw.isdigit() or not 1 <= int(raw) <= MAX_PAUSE_HOURS:
        raise ConsoleError("bad_value")
    why = _why(params, required=True)
    old = account.paused_until
    account.paused_until = timezone.now() + timedelta(hours=int(raw))
    account.pause_reason = f"console: {why}"[:64]
    account.save(update_fields=["paused_until", "pause_reason"])
    log_change(account, "paused_until", old and old.isoformat(timespec="minutes"), account.paused_until.isoformat(timespec="minutes"), actor=f"{_who(user)} (console)", why=why)
    return Result(1)


def account_resume(user, target: str, params: dict) -> Result:
    account = _get_account(target)
    if account.paused_until is None and not account.pause_reason:
        return Result(0, "same")
    why = _why(params, required=True)
    old = account.paused_until
    account.paused_until, account.pause_reason = None, ""
    account.save(update_fields=["paused_until", "pause_reason"])
    log_change(account, "paused_until", old and old.isoformat(timespec="minutes"), None, actor=f"{_who(user)} (console)", why=why)
    return Result(1)


# ---------------------------------------------------------------- messages and chats


def _message_action(user, target: str, fn, label: str) -> Result:
    message = _get(OutreachMessage, target)
    changed = fn(OutreachMessage.objects.filter(pk=message.pk))
    if changed:
        _audit(user, message, label)
    return Result(changed)


def message_skip(user, target: str, params: dict) -> Result:
    return _message_action(user, target, skip_messages, "skip message")


def message_hold(user, target: str, params: dict) -> Result:
    return _message_action(user, target, hold_messages, "hold message")


def message_send_now(user, target: str, params: dict) -> Result:
    """Put a held or skipped message back in the queue. The worker sends it at its next turn and runs every normal
    check at that moment (opt-out, cooldown, send window, account pace and caps, one account per person); it can skip it again."""
    return _message_action(user, target, approve_messages, "send now (back in the queue)")


def chat_take(user, target: str, params: dict) -> Result:
    chat = _get(OutreachConversation, target)
    if chat.state == ConversationState.HUMAN:
        return Result(0, "same")
    chat.state = ConversationState.HUMAN
    chat.save(update_fields=["state"])
    _audit(user, chat, "take chat: the agent stops answering")
    return Result(1)


def chat_give_back(user, target: str, params: dict) -> Result:
    chat = _get(OutreachConversation, target)
    if chat.state != ConversationState.HUMAN:
        return Result(0, "same")
    chat.state = ConversationState.OPEN
    chat.save(update_fields=["state"])
    _audit(user, chat, "give chat back to the agent")
    return Result(1)


# ---------------------------------------------------------------- groups


def group_stop(user, target: str, params: dict) -> Result:
    from outreach.groupagent import decide

    group = _get(OutreachGroup, target)
    if group.stopped:
        return Result(0, "same")
    who = _who(user)
    group.stopped = True
    group.save(update_fields=["stopped"])
    OutreachGroupAction.objects.filter(group=group, status__in=("pending", "claimed")).update(status="cancelled")
    decide.note(group, f"stopped by {who} in the console", actor=who)
    return Result(1)


def group_allow(user, target: str, params: dict) -> Result:
    from outreach.groupagent import decide

    group = _get(OutreachGroup, target)
    if not group.stopped and group.state != "dropped":
        return Result(0, "same")
    who = _who(user)
    group.stopped = False
    group.save(update_fields=["stopped"])
    if group.state == "dropped":
        decide.move(group, "found", f"allowed again by {who}: the agent reads it again", actor=who)
    else:
        decide.note(group, f"allowed by {who} in the console", actor=who)
    return Result(1)


def group_drop(user, target: str, params: dict) -> Result:
    from outreach.groupagent import decide

    group = _get(OutreachGroup, target)
    if group.state == "dropped":
        return Result(0, "same")
    who = _who(user)
    decide.drop(group, f"dropped by {who} in the console", actor=who)
    return Result(1)


def _ad_group(target: str):
    from adminyar.models import TargetGroup

    return _get(TargetGroup, target)


def adgroup_stop(user, target: str, params: dict) -> Result:
    from adminyar.adgroups import results

    group = _ad_group(target)
    if not group.ad_allowed or group.ad_status == "stopped":
        return Result(0, "same")
    results.stop_group(group, f"stopped by {_who(user)}")
    _audit(user, group, "stop ad forwards")
    return Result(1)


def adgroup_resume(user, target: str, params: dict) -> Result:
    from adminyar.adgroups import results

    group = _ad_group(target)
    if not group.ad_allowed or group.ad_status != "stopped":
        return Result(0, "same")
    results.resume_group(group)
    _audit(user, group, "resume ad forwards")
    return Result(1)


def adgroup_allowed(user, target: str, params: dict) -> Result:
    """The ad-allowed flag. Off cancels the group's waiting forwards, the same as when a group leaves the sheet."""
    from adminyar.models import AdForward, AdForwardStatus

    group = _ad_group(target)
    raw = str(params.get("value", "")).strip().lower()
    if raw not in {"on", "off"}:
        raise ConsoleError("bad_value")
    new = raw == "on"
    if group.ad_allowed == new:
        return Result(0, "same")
    group.ad_allowed = new
    if new:
        group.ad_status, group.ad_stop_reason, group.ad_stopped_at = "active", "", None
        group.save(update_fields=["ad_allowed", "ad_status", "ad_stop_reason", "ad_stopped_at"])
    else:
        group.save(update_fields=["ad_allowed"])
        AdForward.objects.filter(group=group, status=AdForwardStatus.PENDING).update(
            status=AdForwardStatus.CANCELLED, error=f"not allowed by {_who(user)}"[:160]
        )
    _audit(user, group, f"ad allowed {'on' if new else 'off'}")
    return Result(1)


# ---------------------------------------------------------------- posts


def _post(target: str):
    from home.models import HomeFeedPost

    return _get(HomeFeedPost, target)


def post_stop(user, target: str, params: dict) -> Result:
    from home.admin_feedposts import stop_post

    post = _post(target)
    if not stop_post(post, _who(user)):
        return Result(0, "same")
    _audit(user, post, "stop post")
    return Result(1)


def post_skip(user, target: str, params: dict) -> Result:
    from home.admin_feedposts import skip_post

    post = _post(target)
    if not skip_post(post, _who(user)):
        return Result(0, "same")
    _audit(user, post, "skip post to the next slot")
    return Result(1)


def post_again(user, target: str, params: dict) -> Result:
    """Same checks as the admin's "send again": approved only when every automatic check passes."""
    from home.admin_feedposts import send_again

    post = _post(target)
    reason = send_again(post, _who(user))
    if reason == "not_closed":
        return Result(0, "same")
    _audit(user, post, f"send again: {reason or 'approved by the checks'}")
    if reason:
        raise ConsoleError("checks_refused")
    return Result(1)


def forward_stop(user, target: str, params: dict) -> Result:
    from adminyar.models import AdForward, AdForwardStatus

    forward = _get(AdForward, target)
    if forward.status != AdForwardStatus.PENDING:
        return Result(0, "same")
    forward.status, forward.error = AdForwardStatus.CANCELLED, f"stopped by {_who(user)}"[:160]
    forward.save(update_fields=["status", "error"])
    _audit(user, forward, "cancel ad forward")
    return Result(1)


# ---------------------------------------------------------------- global switches


def switch(user, target: str, params: dict) -> Result:
    """target: outreach (the stop-all state), dms, groups, posts or ads. value on or off."""
    if target not in SWITCHES:
        raise ConsoleError("bad_target")
    raw = str(params.get("value", "")).strip().lower()
    if raw not in {"on", "off"}:
        raise ConsoleError("bad_value")
    on = raw == "on"
    if target == "outreach":
        obj, field, new = OutreachState.load(), "stopped", not on
    elif target == "dms":
        obj, field, new = OutreachSettings.load(), "sending_enabled", on
    elif target == "groups":
        obj, field, new = OutreachSettings.load(), "groups_enabled", on
    elif target == "scout":
        obj, field, new = OutreachSettings.load(), "scout_enabled", on
    elif target == "posts":
        from home.models import HomeSettings

        obj, field, new = HomeSettings.load(), "feed_posts_on", on
    else:
        from adminyar.models import AdLaneState

        obj, field, new = AdLaneState.load(), "enabled", on
    if getattr(obj, field) == new:
        return Result(0, "same")
    setattr(obj, field, new)
    obj.save(update_fields=[field])
    if target == "scout":
        from outreach.scout import caps

        if on:  # switching on clears an old judge-endpoint pause
            obj.scout_paused_until, obj.scout_pause_reason = None, ""
            obj.save(update_fields=["scout_paused_until", "scout_pause_reason"])
        caps.log(None, "switch", f"scout {'on' if on else 'off'}", actor=_who(user))
    _audit(user, obj, f"switch {target} {'on' if on else 'off'} ({field} = {new})")
    return Result(1)


# ---------------------------------------------------------------- source scout

SCOUT_SETTINGS = {  # field -> (lowest, highest). The highest of the first four is the brief's hard cap: a setting can lower it, never raise it.
    "scout_trials_per_day": (0, 3),
    "scout_max_trials": (0, 15),
    "scout_trial_review_pct": (0, 20),
    "scout_joins_per_day": (0, 1),
    "scout_judge_tokens_per_day": (0, 5_000_000),
    "scout_trial_days": (1, 30),
    "scout_keep_per_week": (0, 1000),
    "scout_max_reject_pct": (1, 100),
    "scout_dead_days": (1, 90),
    "scout_recheck_days": (1, 365),
}


def _candidate(target: str):
    from outreach.models import SourceCandidate

    return _get(SourceCandidate, target)


def source_stop(user, target: str, params: dict) -> Result:
    """Take a source out of the feed now. The scout does not look at it again until an admin allows it."""
    from outreach.models import CandidateState
    from outreach.scout import trial

    candidate = _candidate(target)
    if candidate.state == CandidateState.OFF:
        return Result(0, "same")
    who, why = _who(user), _why(params, required=False)
    trial.switch_off(candidate, f"stopped by {who}" + (f": {why}" if why else ""), recheck=False, actor=who)
    _audit(user, candidate, f"source stop {candidate.username or candidate.invite_hash}")
    return Result(1)


def source_off(user, target: str, params: dict) -> Result:
    """Force off: the source stays off and the scout never rechecks it."""
    from outreach.scout import trial

    candidate = _candidate(target)
    if candidate.forced_off:
        return Result(0, "same")
    who, why = _who(user), _why(params, required=False)
    trial.switch_off(candidate, f"forced off by {who}" + (f": {why}" if why else ""), recheck=False, actor=who, forced=True)
    _audit(user, candidate, f"source force-off {candidate.username or candidate.invite_hash}")
    return Result(1)


def source_allow(user, target: str, params: dict) -> Result:
    """Let the scout look at a stopped, failed or forced-off source again: it is read and judged from the start, and goes through the trial like any other."""
    from outreach.models import CandidateState
    from outreach.scout import caps

    candidate = _candidate(target)
    if candidate.state in (CandidateState.FOUND, CandidateState.JUDGING, CandidateState.PASSED, CandidateState.TRIAL, CandidateState.ACTIVE) and not candidate.forced_off:
        return Result(0, "same")
    who = _who(user)
    candidate.forced_off, candidate.recheck_at, candidate.read_data = False, None, {}
    candidate.save(update_fields=["forced_off", "recheck_at", "read_data", "updated_at"])
    caps.move(candidate, CandidateState.FOUND, f"allowed again by {who}", kind="allow", actor=who)
    _audit(user, candidate, f"source allow {candidate.username or candidate.invite_hash}")
    return Result(1)


def scout_set(user, target: str, params: dict) -> Result:
    """target: one of SCOUT_SETTINGS. value: a whole number inside its range. Logged with old and new value."""
    from outreach.scout import caps

    if target not in SCOUT_SETTINGS:
        raise ConsoleError("bad_target")
    raw = str(params.get("value", "")).strip()
    if not raw.lstrip("-").isdigit():
        raise ConsoleError("bad_value")
    low, high = SCOUT_SETTINGS[target]
    value = int(raw)
    if not low <= value <= high:
        raise ConsoleError("bad_value")
    row = OutreachSettings.load()
    old = getattr(row, target)
    if old == value:
        return Result(0, "same")
    setattr(row, target, value)
    row.save(update_fields=[target])
    who = _who(user)
    caps.log(None, "setting", f"{target}: {old} to {value}", actor=who)
    _audit(user, row, f"scout setting {target} {old} -> {value}")
    return Result(1)


# ---------------------------------------------------------------- evaluator


def eval_label(user, target: str, params: dict) -> Result:
    """Mohammad's good/bad on one judged item. Saying it again changes the answer."""
    from evaluator.models import JudgeScore, Label

    score = _get(JudgeScore, target)
    verdict = str(params.get("value", ""))
    if verdict not in ("good", "bad"):
        raise ConsoleError("bad_value")
    who = _who(user)
    label, created = Label.objects.get_or_create(score=score, defaults={"agent": score.agent, "verdict": verdict, "labeled_by": who})
    if not created:
        if label.verdict == verdict:
            return Result(0, "same")
        label.verdict, label.labeled_by = verdict, who
        label.save(update_fields=["verdict", "labeled_by"])
    return Result(1)


def eval_stop(user, target: str, params: dict) -> Result:
    """Roll back one running evaluator change (target = its id), or all of them (target = all)."""
    from evaluator import changes
    from evaluator.models import Change

    who = _who(user)
    if target == "all":
        count = changes.stop_all(f"stopped by {who}")
        return Result(count, "" if count else "same")
    change = _get(Change, target)
    if change.status != Change.RUNNING:
        return Result(0, "same")
    changes.rollback(change, f"stopped by {who}")
    return Result(1)


HANDLERS = {
    "eval_label": eval_label,
    "eval_stop": eval_stop,
    "source_stop": source_stop,
    "source_allow": source_allow,
    "source_off": source_off,
    "scout_set": scout_set,
    "account_set": account_set,
    "account_pause": account_pause,
    "account_resume": account_resume,
    "message_skip": message_skip,
    "message_hold": message_hold,
    "message_send_now": message_send_now,
    "chat_take": chat_take,
    "chat_give_back": chat_give_back,
    "group_stop": group_stop,
    "group_allow": group_allow,
    "group_drop": group_drop,
    "adgroup_stop": adgroup_stop,
    "adgroup_resume": adgroup_resume,
    "adgroup_allowed": adgroup_allowed,
    "post_stop": post_stop,
    "post_skip": post_skip,
    "post_again": post_again,
    "forward_stop": forward_stop,
    "switch": switch,
}


def run(user, action: str, target: str, params: dict) -> Result:
    """Check the permission, then do the action. Raises ConsoleError("denied") when the admin may not."""
    if action not in HANDLERS:
        raise ConsoleError("bad_action")
    if not allowed(user, action, target):
        raise ConsoleError("denied")
    return HANDLERS[action](user, target, params)
