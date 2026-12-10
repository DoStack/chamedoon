"""Bot reachability: Telegram's `my_chat_member` update for a private chat says the person blocked (kicked) or
restarted (member) one of our bots. One users.BotMembership row per person and bot keeps the latest status.

Both webhooks (courier api.telegram_webhook, housing home.webhook) call `record_update` first; it never raises.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone as dt_timezone

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

# Telegram ChatMember statuses in a private chat with a bot.
_STATUS = {"kicked": "blocked", "member": "member"}


def _when(update: dict) -> datetime:
    try:
        return datetime.fromtimestamp(int(update.get("date")), tz=dt_timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return timezone.now()


def record(telegram_user_id: int, bot: str, status: str, changed_at: datetime | None = None, *, via: str = "update") -> bool:
    """Keep the newest status for (person, bot). An older update changes nothing. True when the row changed."""
    from users.models import BotMembership, User

    when = changed_at or timezone.now()
    with transaction.atomic():
        row = BotMembership.objects.select_for_update().filter(telegram_user_id=telegram_user_id, bot=bot).first()
        if row is not None and row.changed_at > when:
            return False
        user = User.objects.filter(telegram_user_id=telegram_user_id).first()
        if row is None:
            BotMembership.objects.create(
                telegram_user_id=telegram_user_id, user=user, bot=bot, status=status, changed_at=when, via=via
            )
            return True
        row.status, row.changed_at, row.via = status, when, via
        if user is not None:
            row.user = user
        row.save(update_fields=["status", "changed_at", "via", "user"])
        return True


def record_update(update: dict, bot: str) -> bool:
    """A `my_chat_member` update of a private chat: write it. Anything else, or a failure: False, nothing raised."""
    try:
        member = update.get("my_chat_member") if isinstance(update, dict) else None
        if not isinstance(member, dict):
            return False
        if (member.get("chat") or {}).get("type") != "private":
            return False
        sender = member.get("from") or {}
        status = _STATUS.get(str((member.get("new_chat_member") or {}).get("status") or ""))
        if not sender.get("id") or sender.get("is_bot") or status is None:
            return False
        return record(int(sender["id"]), bot, status, _when(member))
    except Exception:  # noqa: BLE001 - bookkeeping never stops a webhook
        logger.exception("bot membership not recorded")
        return False
