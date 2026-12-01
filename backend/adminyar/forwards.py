"""Forwards of our channel posts into outside groups: which group, the group's short link, and what it brought.

    admin forwards a channel post into a group and adds one line:   📢 ... 👈 chamedoon.info/hamburg3
    chamedoon.info/hamburg3   -> LinkClick, then 302 to the channel invite link named g:hamburg3 (made by the housing bot)
    join through g:hamburg3   -> AdminTouch via=join, group=hamburg3 (housing bot chat_member update, attribution.note_join)
    admin pastes the message link into adminyar -> ForwardLog; tg_archive reads the forward and the post's views later

The forward stays a real forward: Telegram counts its views on the channel post itself (the copy in the group shows the
same counter), so views per group are an estimate (post views before vs 24/48 h after), never an exact number.
Plan: projects/chamedoon/exec/FORWARD-ATTRIBUTION-PROPOSAL-2026-12-01.md.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q
from django.utils import timezone

from adminyar.models import AdminTouch, AdminUser, ChannelDayStats, ForwardLog, LinkClick, TargetGroup, TouchVia

logger = logging.getLogger("adminyar")

INVITE_PREFIX = "g:"
CODE = re.compile(r"^[a-z]{3,12}[0-9]{1,3}$")
_USERNAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
_PUBLIC_MSG = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/(?:s/)?([A-Za-z][A-Za-z0-9_]{3,31})/(\d{1,12})(?:[/?#].*)?$", re.IGNORECASE)
_PRIVATE_MSG = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/c/(\d{4,16})/(?:\d+/)?(\d{1,12})(?:[/?#].*)?$", re.IGNORECASE)
_GROUP = re.compile(r"^(?:@|(?:https?://)?(?:t\.me|telegram\.me)/)?([A-Za-z][A-Za-z0-9_]{3,31})/?$", re.IGNORECASE)
# Country channels have no city: their code starts with the country.
COUNTRY_BASE = {"CA": "canada", "DE": "germany"}
PREVIEW_AGENTS = re.compile(r"bot|crawl|spider|preview|facebookexternalhit|whatsapp|slack|discord|curl|python|wget", re.IGNORECASE)


def short_host() -> str:
    return (os.environ.get("SHORT_LINK_HOST") or "chamedoon.info").strip().strip("/")


def short_link(group: TargetGroup) -> str:
    """What people see: chamedoon.info/hamburg3 (no scheme, so it stays short; Telegram still makes it a link)."""
    return f"{short_host()}/{group.code}"


def line(group: TargetGroup) -> str:
    """The one line the admin adds to the forward."""
    from adminyar.posts import place

    return f"📢 آگهی‌های خونه {place(group.channel)} هر روز تو کانال ما 👈 {short_link(group)}"


# --- parsing what the admin pastes -----------------------------------------------
@dataclass
class MessageRef:
    username: str = ""
    chat_id: int | None = None
    message_id: int = 0


def parse_message_link(text: str) -> MessageRef | None:
    """t.me/<group>/<id> or t.me/c/<internal id>/<id> (also with a topic id in between)."""
    text = (text or "").strip()
    if m := _PRIVATE_MSG.match(text):
        return MessageRef(chat_id=int(m.group(1)), message_id=int(m.group(2)))
    if m := _PUBLIC_MSG.match(text):
        return MessageRef(username=m.group(1), message_id=int(m.group(2)))
    return None


def parse_group(text: str) -> MessageRef | None:
    """@group, t.me/group, or a message link of the group."""
    ref = parse_message_link(text)
    if ref:
        return ref
    m = _GROUP.match((text or "").strip())
    if m and m.group(1).lower() not in {"joinchat", "addlist", "share", "c", "s"}:
        return MessageRef(username=m.group(1))
    return None


def find_group(ref: MessageRef) -> TargetGroup | None:
    if ref.username:
        return TargetGroup.objects.filter(username__iexact=ref.username).first()
    if ref.chat_id:
        return TargetGroup.objects.filter(chat_id=ref.chat_id).first()
    return None


# --- groups and codes ---------------------------------------------------------------
def code_base(channel) -> str:
    from home.deeplink import slug

    return (slug(channel.city) if channel.city else COUNTRY_BASE.get(channel.country, channel.country.lower()))[:12] or "group"


def next_code(channel) -> str:
    base = code_base(channel)
    used = set(TargetGroup.objects.filter(code__startswith=base).values_list("code", flat=True))
    n = 1
    while f"{base}{n}" in used:
        n += 1
    return f"{base}{n}"


def make_invite(group: TargetGroup, api=None) -> str:
    """The channel invite link named g:<code>, made once by the housing bot. Blank when the bot cannot."""
    channel = group.channel
    target = channel.chat_id or (f"@{channel.username}" if channel.username else None)
    if target is None:
        return ""
    if api is None:
        from home.bot import call

        api = call
    try:
        result = api("createChatInviteLink", {"chat_id": target, "name": f"{INVITE_PREFIX}{group.code}"[:32]})
    except Exception as exc:  # noqa: BLE001 - no rights there: the public link still works, only joins go uncounted
        logger.warning("No invite link for %s in %s: %s", group.code, channel.username, getattr(exc, "description", exc))
        return ""
    return str((result or {}).get("invite_link") or "")


def create_group(ref: MessageRef, channel, admin: AdminUser | None, title: str = "", api=None) -> TargetGroup:
    """A new outside group with its own code and invite link. An existing group with this username or id is returned."""
    found = find_group(ref)
    if found:
        return found
    for _ in range(5):
        try:
            with transaction.atomic():
                group = TargetGroup.objects.create(
                    code=next_code(channel), username=ref.username, chat_id=ref.chat_id, title=title[:128], channel=channel, created_by=admin
                )
            break
        except IntegrityError:  # two admins took the same number at once
            continue
    else:
        raise RuntimeError("no free group code")
    link = make_invite(group, api=api)
    if link:
        group.invite_link = link
        group.save(update_fields=["invite_link"])
    return group


def target_url(group: TargetGroup) -> str:
    """Where the short link sends people: the group's invite link, else the public channel."""
    return group.invite_link or f"https://t.me/{group.channel.username}"


def record_click(group: TargetGroup, user_agent: str) -> None:
    LinkClick.objects.create(group=group, preview=bool(PREVIEW_AGENTS.search(user_agent or "")))


# --- forwards -----------------------------------------------------------------------
def record_forward(group: TargetGroup, message_id: int, admin: AdminUser | None, *, source: str = "human", account: str = "", posted_at=None, channel=None, channel_message_id=None) -> tuple[ForwardLog, bool]:
    """(row, created). The same group message twice is one forward."""
    row, created = ForwardLog.objects.get_or_create(
        group=group,
        group_message_id=message_id,
        defaults={
            "admin_user": admin,
            "source": source,
            "account": account or (admin.team_account if admin else ""),
            "posted_at": posted_at or timezone.now(),
            "channel": channel,
            "channel_message_id": channel_message_id,
        },
    )
    return row, created


def admin_for_group(group: TargetGroup, when: datetime) -> AdminUser | None:
    """Who gets the credit for a join through this group's link: the last forward there before it, else who added the group."""
    last = group.forwards.filter(posted_at__lte=when, admin_user__isnull=False).order_by("-posted_at").first()
    return last.admin_user if last else group.created_by


def note_join(chat_member: dict, user_id: int, name: str, channel) -> bool:
    """A join through a g:<code> invite link (called from attribution.note_join)."""
    from adminyar import attribution

    group = TargetGroup.objects.filter(code=name[len(INVITE_PREFIX) :]).first()
    if group is None:
        return False
    admin = admin_for_group(group, timezone.now())
    if admin is None:
        return False
    return attribution._touch(user_id, admin, TouchVia.JOIN, start_param=name, channel=channel or group.channel, group=group)


# --- numbers --------------------------------------------------------------------------
@dataclass
class GroupStats:
    group: TargetGroup
    forwards: int = 0
    alive: int = 0
    gone: int = 0
    views: int | None = None  # estimate: post views 24 h after minus at the forward, summed over forwards with both
    clicks: int = 0
    joins: int = 0
    starts: int = 0


def group_stats(since: datetime, until: datetime) -> list[GroupStats]:
    """Per group for [since, until): forwards, still there / gone, view estimate, link clicks, channel joins, and how many of
    the people who joined started the housing bot after joining."""
    from users.models import BotKind, BotStart

    out: dict[int, GroupStats] = {}

    def get(group: TargetGroup) -> GroupStats:
        return out.setdefault(group.pk, GroupStats(group=group))

    for row in ForwardLog.objects.filter(posted_at__gte=since, posted_at__lt=until).select_related("group__channel"):
        s = get(row.group)
        s.forwards += 1
        if row.alive is True:
            s.alive += 1
        elif row.alive is False:
            s.gone += 1
        if row.views_24h is not None and row.views_start is not None:
            s.views = (s.views or 0) + max(0, row.views_24h - row.views_start)
    clicks = LinkClick.objects.filter(created_at__gte=since, created_at__lt=until, preview=False).values("group").annotate(n=Count("id"))
    groups = {g.pk: g for g in TargetGroup.objects.select_related("channel")}
    for c in clicks:
        get(groups[c["group"]]).clicks = c["n"]
    joins = AdminTouch.objects.filter(via=TouchVia.JOIN, group__isnull=False, created_at__gte=since, created_at__lt=until)
    for touch in joins:
        s = get(groups[touch.group_id])
        s.joins += 1
        if BotStart.objects.filter(bot=BotKind.HOUSING, telegram_user_id=touch.telegram_user_id, started_at__gte=touch.created_at).exists():
            s.starts += 1
    return sorted(out.values(), key=lambda s: (-s.joins, -s.clicks, -(s.views or 0), -s.forwards, s.group.code))


def channel_totals(since: datetime, until: datetime) -> dict[str, int]:
    """Telegram's own numbers over all our channels: views and new followers that came from groups (exact, but not per group)."""
    total = {"views_groups": 0, "views_all": 0, "followers_groups": 0, "days": 0}
    days = set()
    for row in ChannelDayStats.objects.filter(day__gte=since.date(), day__lt=until.date()):
        days.add(row.day)
        total["views_groups"] += int((row.views_by_source or {}).get("Groups") or 0)
        total["views_all"] += sum(int(v or 0) for v in (row.views_by_source or {}).values())
        total["followers_groups"] += int((row.new_followers_by_source or {}).get("Groups") or 0)
    total["days"] = len(days)
    return total


def recent_groups(limit: int = 8) -> list[TargetGroup]:
    """Groups with the newest forwards first, then the newest added."""
    used = list(TargetGroup.objects.annotate(last=Max("forwards__posted_at")).filter(last__isnull=False).order_by("-last")[:limit])
    seen, out = set(), []
    for group in used + list(TargetGroup.objects.order_by("-created_at")[:limit]):
        if group.pk not in seen:
            seen.add(group.pk)
            out.append(group)
    return out[:limit]


def due_checks(now: datetime | None = None) -> list[ForwardLog]:
    """Forwards to read now: new ones (post and start views unknown), and those past 24 h or 48 h without that number."""
    now = now or timezone.now()
    q = Q(checked_at__isnull=True) | Q(views_24h__isnull=True, posted_at__lte=now - timedelta(hours=24)) | Q(views_48h__isnull=True, posted_at__lte=now - timedelta(hours=48))
    return list(ForwardLog.objects.filter(q, posted_at__gte=now - timedelta(days=4)).select_related("group", "admin_user").order_by("posted_at")[:40])
