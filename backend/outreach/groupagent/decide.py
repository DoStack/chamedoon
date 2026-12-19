"""The decision table of the group agent. Every function here changes a group, and every change is an event with its reason.

Checks come 10 minutes, 1 hour, 24 hours and 48 hours after a post:
  still there and it opened       -> keep the group
  still there, 0 opens, 2 posts   -> change the text version once, then drop
  deleted                         -> stop in this group, never retry from another account, re-read the rules,
                                     ask one admin once, openly as Chamedoon
  cannot write / muted / banned   -> drop, keep the reason, no new account for the same group
  slow mode / wait                -> wait the full time
  account limited                 -> no group work from that account for 14 days
  3 deleted in 7 days, any group  -> all group posting stops for 7 days, then one trial post
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.db import transaction

from outreach.groupagent import limits
from outreach.models import (
    GroupActionKind,
    GroupActionStatus,
    GroupState,
    OutreachAccount,
    OutreachAccountEvent,
    OutreachGroup,
    OutreachGroupAction,
    OutreachGroupEvent,
    OutreachHealthEvent,
    OutreachSettings,
)

RULE = "rule:group-agent"
REREAD = "reread_after_delete"  # text of the READ action that follows a deletion


def move(group: OutreachGroup, to_state: str, reason: str, *, seen: str = "", actor: str = RULE, now: datetime | None = None, judge: dict | None = None) -> None:
    """Change a group's state and write why. Nothing else may change `state`."""
    now = now or limits.now()
    before = group.state
    group.state = to_state
    group.reason = reason[:300]
    group.state_at = now
    group.save(update_fields=["state", "reason", "state_at"])
    OutreachGroupEvent.objects.create(group=group, from_state=before, to_state=to_state, reason=reason[:300], seen=seen[:2000], actor=actor[:64], judge=judge)


def note(group: OutreachGroup, reason: str, *, seen: str = "", actor: str = RULE) -> None:
    """A decision that keeps the state (a version change, an answer waited for)."""
    OutreachGroupEvent.objects.create(group=group, from_state=group.state, to_state=group.state, reason=reason[:300], seen=seen[:2000], actor=actor[:64])


def limit_account(account: OutreachAccount, detail: str, now: datetime | None = None) -> None:
    """An account was limited while it worked in groups: no group work from it for 14 days."""
    OutreachAccountEvent.objects.create(account=account, code=limits.GROUP_LIMIT, detail=detail[:300], actor=RULE)


def health(key: str, detail: str) -> None:
    """One line for the daily note. A person is told only when a person is needed (outreach.accounts does that)."""
    OutreachHealthEvent.objects.create(key=key[:64], detail=detail[:1000])


def drop(group: OutreachGroup, reason: str, *, seen: str = "", actor: str = RULE, now: datetime | None = None, judge: dict | None = None) -> None:
    """Out for good: cancel what is waiting for this group. The account is kept so no other account takes it."""
    OutreachGroupAction.objects.filter(group=group, status__in=(GroupActionStatus.PENDING, GroupActionStatus.CLAIMED)).update(status=GroupActionStatus.CANCELLED)
    if group.state != GroupState.DROPPED:
        move(group, GroupState.DROPPED, reason, seen=seen, actor=actor, now=now, judge=judge)


def post_done(group: OutreachGroup, action: OutreachGroupAction, message_id: int | None, now: datetime | None = None) -> None:
    """A reply or post went out: the checks at 10 minutes, 1 hour, 24 hours and 48 hours are booked at once."""
    now = now or limits.now()
    action.status = GroupActionStatus.DONE
    action.done_at = now
    action.tg_message_id = message_id
    action.save(update_fields=["status", "done_at", "tg_message_id"])
    group.last_post_at = now
    group.save(update_fields=["last_post_at"])
    for stage, wait in limits.CHECK_AFTER.items():
        OutreachGroupAction.objects.create(
            group=group, account=action.account, kind=GroupActionKind.CHECK, parent=action, stage=stage, due_at=now + wait, tg_message_id=message_id
        )
    if group.state == GroupState.JOINED:
        move(group, GroupState.TRIAL, "first post sent; waiting for the checks", now=now)


def posts_since_change(group: OutreachGroup) -> list[OutreachGroupAction]:
    """Finished posts in this group since its text version was last changed, oldest first."""
    since = OutreachGroupEvent.objects.filter(group=group, actor="rule:variant").order_by("-created_at").values_list("created_at", flat=True).first()
    posts = OutreachGroupAction.objects.filter(group=group, kind__in=limits.POSTING_KINDS, status=GroupActionStatus.DONE)
    if since:
        posts = posts.filter(created_at__gte=since)
    return list(posts.order_by("created_at"))


def check_done(check: OutreachGroupAction, *, alive: bool, opens: int, now: datetime | None = None) -> str:
    """Apply one survival check. Returns what was decided: kept, waiting, resting, changed, dropped, deleted."""
    now = now or limits.now()
    group, post = check.group, check.parent
    check.status = GroupActionStatus.DONE
    check.done_at = now
    check.alive = alive
    check.opens = opens
    check.save(update_fields=["status", "done_at", "alive", "opens"])
    if group is None or post is None or group.state == GroupState.DROPPED:
        return "ignored"
    if not alive:
        return deleted(group, post, check, now=now)
    if check.stage < limits.LAST_CHECK:
        return "waiting"  # the verdict is at 48 hours
    seen = f"post {post.id} still there after 48 h, {opens} opens by its own link"
    if opens > 0:
        move(group, GroupState.ACTIVE, f"survived 48 h and {opens} opened the link: keep this group", seen=seen, now=now)
        return "kept"
    quiet = [item for item in posts_since_change(group) if not _opened(item)]
    if len(quiet) < limits.POSTS_BEFORE_VERDICT:
        move(group, GroupState.RESTING, "survived 48 h but nobody opened the link yet; one more post will show", seen=seen, now=now)
        return "resting"
    if not group.variant_changed:
        group.variant = 2 if group.variant == 1 else 1
        group.variant_changed = True
        group.save(update_fields=["variant", "variant_changed"])
        OutreachGroupEvent.objects.create(
            group=group,
            from_state=group.state,
            to_state=GroupState.RESTING,
            reason="2 posts, 0 opens: change the text version once",
            seen=seen,
            actor="rule:variant",
        )
        move(group, GroupState.RESTING, "2 posts, 0 opens: text version changed once", seen=seen, now=now)
        return "changed"
    drop(group, "2 more posts with the other version, still 0 opens: not worth it", seen=seen, now=now)
    return "dropped"


def _opened(post: OutreachGroupAction) -> bool:
    last = post.checks.filter(stage=limits.LAST_CHECK, status=GroupActionStatus.DONE).first()
    return bool(last and last.opens > 0)


def deleted(group: OutreachGroup, post: OutreachGroupAction, check: OutreachGroupAction, *, now: datetime) -> str:
    """The group removed our post. Stop here, keep the account, read the rules again, maybe ask one admin once."""
    OutreachGroupAction.objects.filter(parent=post, status=GroupActionStatus.PENDING).update(status=GroupActionStatus.CANCELLED)
    move(
        group,
        GroupState.CHECKING,
        "our post was deleted: stopped posting here, reading the rules again before anything else",
        seen=f"post {post.id} was gone at check {check.stage} of 4",
        now=now,
    )
    OutreachGroupAction.objects.filter(group=group, kind__in=(GroupActionKind.READ, GroupActionKind.ASK_ADMIN), status=GroupActionStatus.PENDING).update(status=GroupActionStatus.CANCELLED)
    OutreachGroupAction.objects.create(group=group, account=post.account, kind=GroupActionKind.READ, due_at=now, text=REREAD)
    from outreach.groupagent import feedback

    feedback.learn(group, why=f"post {post.id} was deleted", now=now)
    stop_all_if_needed(now)
    return "deleted"


def reread_done(group: OutreachGroup, *, rules_forbid: bool, admin_known: bool, reason: str, now: datetime | None = None) -> str:
    """After a deletion the rules were read again: drop, or ask one admin once, or drop when there is nobody to ask."""
    now = now or limits.now()
    if rules_forbid:
        drop(group, f"our post was deleted and the rules forbid it: {reason}", now=now)
        return "dropped"
    asked_before = OutreachGroupAction.objects.filter(group=group, kind=GroupActionKind.ASK_ADMIN).exists()
    if asked_before or group.asked_admin_at:
        drop(group, "our post was deleted again after we already asked the admin once", now=now)
        return "dropped"
    if not admin_known:
        drop(group, "our post was deleted and no admin could be found to ask", now=now)
        return "dropped"
    return "ask_admin"


def asked(group: OutreachGroup, action: OutreachGroupAction, now: datetime | None = None) -> None:
    now = now or limits.now()
    action.status = GroupActionStatus.DONE
    action.done_at = now
    action.save(update_fields=["status", "done_at"])
    group.asked_admin_at = now
    group.save(update_fields=["asked_admin_at"])
    move(group, GroupState.ASKED_ADMIN, f"asked the admin @{group.admin_username or group.admin_user_id} once, as Chamedoon; waiting up to 7 days", now=now)


def admin_answered(group: OutreachGroup, decision: str, conditions: str, seen: str, now: datetime | None = None) -> str:
    """The admin's answer, already classified: yes -> active with conditions; no -> drop; unclear -> keep waiting."""
    now = now or limits.now()
    if decision == "yes":
        group.conditions = conditions
        group.save(update_fields=["conditions"])
        move(group, GroupState.ACTIVE, "the admin allowed us" + (f": {conditions}" if conditions else ""), seen=seen, actor="admin-answer", now=now)
        return "active"
    if decision == "no":
        drop(group, "the admin said no", seen=seen, actor="admin-answer", now=now)
        return "dropped"
    if group.asked_admin_at and now - group.asked_admin_at >= limits.ADMIN_WAIT:
        drop(group, "no clear answer from the admin in 7 days", seen=seen, now=now)
        return "dropped"
    return "waiting"


def cannot_post(group: OutreachGroup, action: OutreachGroupAction, code: str, now: datetime | None = None) -> None:
    """Muted, banned or not allowed to write: drop, keep the reason, the same account stays so no other one tries."""
    now = now or limits.now()
    action.status = GroupActionStatus.FAILED
    action.error = code[:200]
    action.done_at = now
    action.save(update_fields=["status", "error", "done_at"])
    drop(group, f"we cannot write here ({code}); no other account will try", seen=code, now=now)


def slow_mode(action: OutreachGroupAction, seconds: int, now: datetime | None = None) -> None:
    """The group makes members wait between messages: wait the full time, then the same message goes out."""
    now = now or limits.now()
    action.status = GroupActionStatus.PENDING
    action.claimed_at = None
    action.due_at = now + timedelta(seconds=max(int(seconds), 60) + 60)
    action.error = f"slow_mode_{int(seconds)}"
    action.save(update_fields=["status", "claimed_at", "due_at", "error"])


def account_limited(group: OutreachGroup | None, action: OutreachGroupAction, code: str, now: datetime | None = None) -> None:
    """Telegram limited the account: this task is cancelled and the account does no group work for 14 days."""
    now = now or limits.now()
    action.status = GroupActionStatus.FAILED
    action.error = code[:200]
    action.done_at = now
    action.save(update_fields=["status", "error", "done_at"])
    limit_account(action.account, f"{code} while {action.kind} in group {getattr(group, 'id', '-')}", now)
    OutreachGroupAction.objects.filter(account=action.account, status=GroupActionStatus.PENDING).exclude(pk=action.pk).update(status=GroupActionStatus.CANCELLED)
    health("group_account_limited", f"{action.account.name}: {code}; no group work for 14 days")


def stop_all_if_needed(now: datetime) -> bool:
    """3 deleted posts in 7 days over all groups: every group stops for 7 days, then one trial post."""
    row = OutreachSettings.load()
    since = now - limits.DELETION_WINDOW
    if row.groups_restart_at and row.groups_restart_at > since:
        since = row.groups_restart_at
    gone = OutreachGroupAction.objects.filter(kind=GroupActionKind.CHECK, alive=False, done_at__gte=since).values("parent_id").distinct().count()
    trial_failed = bool(row.groups_restart_at and row.groups_restart_at <= now and gone >= 1 and limits.restart_block(now) == "restart_trial_waits")
    if gone < limits.DELETIONS_TO_STOP and not trial_failed:
        return False
    if row.groups_paused_until and row.groups_paused_until > now:
        return True
    until = now + limits.STOP_FOR
    row.groups_paused_until = until
    row.groups_restart_at = until
    row.save(update_fields=["groups_paused_until", "groups_restart_at"])
    with transaction.atomic():
        OutreachGroupAction.objects.filter(kind__in=limits.POSTING_KINDS, status=GroupActionStatus.PENDING).update(status=GroupActionStatus.CANCELLED)
    health("groups_stopped", f"{gone} deleted posts in 7 days: all group posting stops until {until:%Y-%m-%d}, then one trial post")
    return True


def stale_admin_waits(now: datetime | None = None) -> int:
    """Groups where the admin has not answered in 7 days are dropped. Returns how many."""
    now = now or limits.now()
    count = 0
    for group in OutreachGroup.objects.filter(state=GroupState.ASKED_ADMIN, asked_admin_at__lte=now - limits.ADMIN_WAIT):
        drop(group, "no answer from the admin in 7 days", now=now)
        count += 1
    return count
