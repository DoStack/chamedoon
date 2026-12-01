"""The outreach funnel of the 2026-12-01 review, from our own tables. Reads only.

One row per first DM that went out (status SENT, a first-contact kind, `sent_at` in the window). For its recipient,
counted only after that DM:

    replied    they answered (`replied_at`)
    opened     they opened their own link in the Mini App, signed in (`opened_at`)
    bot        they started the housing bot (`bot_started_at`)
    member     bot or Mini App (`member_at`)
    joined     they joined one of our channels (adminyar.ChannelAdminEvent, the archived admin log: only since the
               archive started on 2026-12-01, and Telegram keeps 48 h of it)
    active     an alert confirmed or their own ad opened (`active_at`), or a contact reveal, save, search or upload
    returned   activity of theirs (open, Mini App entry, bot start, reveal, save, search, upload) on 2 or more UTC days
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime

from outreach.attribution import segment_of
from outreach.models import FIRST_CONTACT_KINDS, OutreachMessage, OutreachStatus

COLUMNS = ("sent", "replied", "opened", "bot", "member", "joined", "active", "returned")
BY = ("account", "kind", "segment", "source", "variant", "city")
JOIN_KINDS = ("ParticipantJoin", "ParticipantJoinByInvite", "ParticipantJoinByRequest")


def _key(message: OutreachMessage, name: str) -> str:
    if name == "account":
        return message.account.name if message.account_id else "-"
    if name == "segment":
        return segment_of(message.kind)
    if name == "source":
        listing = message.listing
        return listing.post.source.username if listing is not None and listing.post_id else "-"
    return getattr(message, name) or "-"


def _events(ids: set[int], since: datetime) -> tuple[dict[int, list[datetime]], dict[int, list[datetime]], dict[int, list[datetime]]]:
    """(any activity, doing something, channel joins) per Telegram id, from `since` on."""
    from adminyar.models import ChannelAdminEvent
    from home.models import ContactReveal, HomeEntry, HomeSaved, HomeSearchQuery, HomeUpload
    from users.models import BotKind, BotStart

    seen: dict[int, list[datetime]] = defaultdict(list)
    did: dict[int, list[datetime]] = defaultdict(list)
    joins: dict[int, list[datetime]] = defaultdict(list)
    if not ids:
        return seen, did, joins
    for tid, at in HomeEntry.objects.filter(telegram_user_id__in=ids, created_at__gte=since).values_list("telegram_user_id", "created_at"):
        seen[tid].append(at)
    for tid, at in BotStart.objects.filter(bot=BotKind.HOUSING, telegram_user_id__in=ids, started_at__gte=since).values_list("telegram_user_id", "started_at"):
        seen[tid].append(at)
    for tid, at in HomeSearchQuery.objects.filter(telegram_user_id__in=ids, created_at__gte=since).values_list("telegram_user_id", "created_at"):
        seen[tid].append(at)
        did[tid].append(at)
    for model in (ContactReveal, HomeSaved, HomeUpload):
        for tid, at in model.objects.filter(user__telegram_user_id__in=ids, created_at__gte=since).values_list("user__telegram_user_id", "created_at"):
            seen[tid].append(at)
            did[tid].append(at)
    for tid, at in ChannelAdminEvent.objects.filter(kind__in=JOIN_KINDS, telegram_user_id__in=ids, date__gte=since).values_list("telegram_user_id", "date"):
        joins[tid].append(at)
    return seen, did, joins


def rows(*, since: datetime, by: str = "account") -> list[dict]:
    if by not in BY:
        raise ValueError(f"--by must be one of {', '.join(BY)}")
    messages = list(
        OutreachMessage.objects.filter(status=OutreachStatus.SENT, kind__in=FIRST_CONTACT_KINDS, sent_at__gte=since)
        .select_related("account", "listing__post__source")
        .order_by("sent_at", "pk")
    )
    ids = {message.recipient_telegram_id for message in messages if message.recipient_telegram_id}
    seen, did, joins = _events(ids, since)
    groups: dict[str, dict] = defaultdict(lambda: dict.fromkeys(COLUMNS, 0))
    for message in messages:
        row = groups[_key(message, by)]
        sent = message.sent_at
        tid = message.recipient_telegram_id or 0
        after = [at for at in seen.get(tid, []) if at >= sent]
        days: set[date] = {at.date() for at in after}
        days.update(at.date() for at in (message.opened_at, message.bot_started_at) if at is not None and at >= sent)
        row["sent"] += 1
        row["replied"] += message.replied_at is not None
        row["opened"] += message.opened_at is not None
        row["bot"] += message.bot_started_at is not None
        row["member"] += message.member_at is not None
        row["joined"] += any(at >= sent for at in joins.get(tid, []))
        row["active"] += message.active_at is not None or any(at >= sent for at in did.get(tid, []))
        row["returned"] += len(days) >= 2
    out = [{by: key, **row} for key, row in sorted(groups.items(), key=lambda item: (-item[1]["sent"], item[0]))]
    if out:
        out.append({by: "total", **{name: sum(row[name] for row in out) for name in COLUMNS}})
    return out


def table(data: list[dict], by: str) -> str:
    """Plain text: each count, and its share of sent in brackets."""
    head = [by, *COLUMNS]
    body = []
    for row in data:
        sent = row["sent"]
        cells = [str(row[by]), str(sent)]
        cells += [f"{row[name]} ({row[name] * 100 // sent if sent else 0}%)" for name in COLUMNS[1:]]
        body.append(cells)
    widths = [max(len(line[index]) for line in [head, *body]) for index in range(len(head))]
    lines = ["  ".join(cell.ljust(width) for cell, width in zip(line, widths)).rstrip() for line in [head, *body]]
    return "\n".join(lines)
