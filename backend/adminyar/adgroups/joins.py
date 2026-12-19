"""Joining the ad groups (2026-12-18): every outreach account joins every ad group where it can post, a few a day, with random gaps,
so a held or banned account never stops a group's daily send (the same send goes to the next member, see plan.rebalance).

The backend decides which group an account joins next; the worker does one join and reports a word. Never touches sessions or tokens.
Skipped: the lane account (already in), a group without a public username (a private group cannot be joined by name), a group where
any account found that posting is forbidden, a group that banned this account or where it cannot write, a group outside 9-21 local.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta

from django.utils import timezone

from adminyar.adgroups import ACCOUNTS
from adminyar.models import AdLaneState, AdMember, TargetGroup

JOIN_PER_DAY = 3  # per account, per Toronto day
GAP_MIN, GAP_MAX = 40, 90  # minutes between two joins of one account (random, fixed per attempt)
HOURS = (9, 21)  # group-local hours joins may happen
PENDING_RETRY = timedelta(days=3)  # a join task that never reported is tried again after this
ERROR_RETRY = timedelta(days=1)
FULL_RETRY = timedelta(days=7)
FINAL = ("member", "banned", "no_write", "private", "request_sent", "left")  # never tried again by itself


def gap_after(last: datetime) -> timedelta:
    """Random gap, fixed for one last attempt so polling every 2 minutes does not bias it toward the minimum."""
    return timedelta(minutes=random.Random(int(last.timestamp())).randint(GAP_MIN, GAP_MAX))


def _day_start(now: datetime) -> datetime:
    from adminyar.adgroups.plan import toronto_day_range

    return toronto_day_range(now)[0]


def next_join(account: str, now: datetime | None = None) -> AdMember | None:
    """The group this account joins now, as a pending member row, or None (cap, gap, hold, nothing left to join)."""
    from adminyar.adgroups import plan

    now = now or timezone.now()
    state = AdLaneState.load()
    if account == state.account or account not in ACCOUNTS or plan.can_work(account, state, now, joining=True):
        return None
    mine = AdMember.objects.filter(account=account)
    if mine.filter(tried_at__gte=_day_start(now)).count() >= JOIN_PER_DAY:
        return None
    last = mine.exclude(tried_at=None).order_by("-tried_at").values_list("tried_at", flat=True).first()
    if last and now - last < gap_after(last):
        return None
    if mine.filter(state="flood", until__gt=now).exists():
        return None  # Telegram asked this account to wait: no join of any group until then
    forbidden = set(AdMember.objects.filter(state="no_write").values_list("group_id", flat=True))
    rows = {m.group_id: m for m in mine}
    count = {}
    for gid in AdMember.objects.filter(state="member").values_list("group_id", flat=True):
        count[gid] = count.get(gid, 0) + 1
    options = []
    for group in TargetGroup.objects.filter(ad_allowed=True, ad_status="active").exclude(username="").order_by("pk"):
        if group.pk in forbidden or account in plan.blocked_accounts(group, now):
            continue
        row = rows.get(group.pk)
        if row is not None and (row.state in FINAL or (row.until and row.until > now)):
            continue
        local = now.astimezone(plan.group_tz(group))
        if not HOURS[0] <= local.hour < HOURS[1]:
            continue
        options.append((count.get(group.pk, 0), group.pk, group, row))
    if not options:
        return None
    _n, _pk, group, row = min(options, key=lambda t: t[:2])
    row, _created = AdMember.objects.get_or_create(group=group, account=account)
    row.state, row.can_write, row.tried_at, row.until, row.error = "pending", False, now, now + PENDING_RETRY, ""
    row.save(update_fields=["state", "can_write", "tried_at", "until", "error"])
    return row


def report_join(row: AdMember, result: str, now: datetime | None = None) -> AdMember:
    """The worker's word: joined, banned, private, request_sent, full, no_write, flood:<name>:<seconds>, anything else is an error (retried later)."""
    now = now or timezone.now()
    word, _sep, rest = (result or "").partition(":")
    word = word.strip().lower()
    row.tried_at = now
    row.error = (result or "")[:120]
    row.until = None
    if word == "joined":
        row.state, row.can_write, row.joined_at, row.error = "member", True, now, ""
    elif word == "banned":
        row.state, row.can_write = "banned", False
    elif word in ("private", "request_sent"):
        row.state, row.can_write = word, False
    elif word == "no_write":  # the group forbids posting for everyone: nobody joins it again
        row.state, row.can_write = "no_write", False
    elif word == "full":
        row.state, row.can_write, row.until = "full", False, now + FULL_RETRY
    elif word == "flood":
        try:
            seconds = int(rest.rsplit(":", 1)[-1])
        except ValueError:
            seconds = 3600
        row.state, row.can_write, row.until = "flood", False, now + timedelta(seconds=max(seconds, 600) + 300)
    else:
        row.state, row.can_write, row.until = "error", False, now + ERROR_RETRY
    row.save()
    return row


def summary() -> dict[str, dict[str, int]]:
    """account -> {state: count} for the report."""
    out: dict[str, dict[str, int]] = {a: {} for a in ACCOUNTS}
    for m in AdMember.objects.all():
        out.setdefault(m.account, {})
        out[m.account][m.state] = out[m.account].get(m.state, 0) + 1
    return out
