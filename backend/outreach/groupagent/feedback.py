"""What happens after our post: learn from deletions and warnings, answer people who talk to us.

- A deleted post or an admin warning is stored as a rule for that group (`group.learned`): first no links, then no
  media. The existing decision table (decide.py) still decides adapt or stop.
- A positive reply or a question under our post, and every mention or reply to our account in any group, is answered in
  the group after a human delay of 30 s to 4 min. One answer per person.
"""

from __future__ import annotations

import random
import re
from datetime import datetime, timedelta

from outreach.groupagent import decide, limits
from outreach.models import GroupActionKind, GroupActionStatus, OutreachAccount, OutreachGroup, OutreachGroupAction

DELAY_SECONDS = (30, 240)
WARNING = re.compile(r"ممنوع|اخطار|تذکر|حذف|قانون|تبلیغ|اسپم|spam|not allowed|no ads|against the rules", re.I)
POSITIVE = re.compile(r"ممنون|مرسی|دمت گرم|عالی|مفید|خوب بود|thanks|thank you|great|nice|helpful", re.I)
QUESTION = re.compile(r"[؟?]|چطور|چگونه|کجا|چند|آیا|how|where|what|which|can you", re.I)
MAX_FROM_POST = 2


def learn(group: OutreachGroup, *, why: str, now: datetime) -> dict:
    """Store the next rule for this group. First link-free posts, then no media; the table decides adapt or stop."""
    rules = dict(group.learned or {})
    if not rules.get("no_links"):
        rules["no_links"] = True
    elif not rules.get("no_media"):
        rules["no_media"] = True
    rules["last"] = f"{why} ({now.date().isoformat()})"
    group.learned = rules
    group.save(update_fields=["learned"])
    decide.note(group, f"learned for this group: {', '.join(k for k in ('no_links', 'no_media') if rules.get(k))}; {why}")
    return rules


def allows_links(group: OutreachGroup) -> bool:
    return not (group.learned or {}).get("no_links")


def _answered(group: OutreachGroup) -> set[int]:
    return set(
        OutreachGroupAction.objects.filter(group=group, kind=GroupActionKind.REPLY)
        .exclude(status=GroupActionStatus.CANCELLED)
        .exclude(target_user_id=None)
        .values_list("target_user_id", flat=True)
    )


def _queue(group: OutreachGroup, account: OutreachAccount, item: dict, now: datetime) -> bool:
    from outreach.groupagent.results import _make_text

    if limits.action_block(account, GroupActionKind.REPLY, now):
        return False
    delay = timedelta(seconds=random.uniform(*DELAY_SECONDS))
    reply = OutreachGroupAction.objects.create(
        group=group,
        account=account,
        kind=GroupActionKind.REPLY,
        post_kind="reply",
        target_user_id=item["user_id"],
        reply_to_id=item["id"],
        due_at=now + delay,
        seen=str(item.get("text") or "")[:500],
    )
    if _make_text(group, reply, str(item["text"]), "reply", None):
        return True
    reply.delete()
    return False


def answer(group: OutreachGroup, account: OutreachAccount, items: list, *, now: datetime, from_post: bool) -> int:
    """Queue answers (one per person). Warnings from others are learned from, not answered."""
    done, seen = 0, _answered(group)
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("user_id"), int) or not isinstance(item.get("id"), int):
            continue
        text = str(item.get("text") or "").strip()
        if item["user_id"] in seen or len(text) < 3 or item.get("ours"):
            continue
        if WARNING.search(text) and from_post:
            learn(group, why="someone warned us under our post", now=now)
            continue
        if not (QUESTION.search(text) or POSITIVE.search(text) or not from_post):
            continue
        if from_post and done >= MAX_FROM_POST:
            break
        if _queue(group, account, item, now):
            seen.add(item["user_id"])
            done += 1
    return done


def live(
    *, account_name: str, chat_tg_id: int, message_id: int, user_id: int, username: str = "", text: str, reply_to_id: int | None, mention: bool, is_bot: bool = False, now: datetime | None = None
) -> str:
    """The worker saw a reply to one of our messages in a group, or an @mention of our account. "" = an answer is queued.

    One answer per person per group, 30 s to 4 min later, inside every limit of the account. The words of the person are
    stored on the answer (`seen`), so the console shows who said what and what we replied.
    """
    now = now or limits.now()
    if is_bot or user_id <= 0:
        return "bot"
    account = OutreachAccount.objects.filter(name=account_name).first()
    group = OutreachGroup.objects.filter(tg_id=chat_tg_id).first()
    if account is None or group is None or group.account_id != account.id or group.state not in limits.LIVE_STATES:
        return "not_our_group"
    if account.name not in limits.GROUP_ACCOUNTS:
        return "not_a_group_account"
    if OutreachGroupAction.objects.filter(group=group, kind=GroupActionKind.REPLY, reply_to_id=message_id).exists():
        return "duplicate"
    if not mention:
        ours = OutreachGroupAction.objects.filter(
            group=group, kind__in=limits.POSTING_KINDS, status=GroupActionStatus.DONE, tg_message_id=reply_to_id
        ).exists() if reply_to_id else False
        if not ours:
            return "not_a_reply_to_us"
    if limits.settings_block(now) or limits.restart_block(now) or limits.group_block(group, now, answering=True):
        return "blocked"
    if WARNING.search(text or "") and not mention:
        learn(group, why="someone warned us in a reply to our message", now=now)
        return "warning_learned"
    if user_id in _answered(group):
        return "already_answered"
    queued = answer(group, account, [{"user_id": user_id, "id": message_id, "text": text or "", "ours": False}], now=now, from_post=False)
    return "" if queued else "not_queued"
