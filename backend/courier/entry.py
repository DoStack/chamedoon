"""Courier Mini App opens (CourierEntry) and courier contact reveals (CourierContactReveal), for Pulse.

Both helpers never raise: bookkeeping must not stop a sign-in or a page.
"""

from __future__ import annotations

import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from home.entry import REPEAT_WINDOW, source_of, start_param_of

logger = logging.getLogger(__name__)


def record_open(telegram_user_id: int | None, init_data: str = "", *, start_param: str | None = None, surface: str = "app") -> bool:
    """One CourierEntry per courier Mini App open. Call before the sign-in upserts the user, so `first_open` is right."""
    from courier.models import CourierEntry
    from users.models import BotKind, User
    from users.telegram import signed_by_home_bot

    try:
        param = (start_param if start_param is not None else start_param_of(init_data) or "").strip()[:64]
        since = timezone.now() - REPEAT_WINDOW
        if telegram_user_id and CourierEntry.objects.filter(
            telegram_user_id=telegram_user_id, start_param=param, created_at__gte=since
        ).exists():
            return False
        first = not User.objects.filter(telegram_user_id=telegram_user_id).exists() if telegram_user_id else False
        bot = BotKind.HOUSING if init_data and signed_by_home_bot(init_data) else BotKind.COURIER
        CourierEntry.objects.create(
            telegram_user_id=telegram_user_id,
            start_param=param,
            source=source_of(param)[0][:32],
            bot=bot,
            surface=surface[:8],
            first_open=first,
        )
        return True
    except Exception:  # noqa: BLE001 - never blocks sign-in
        logger.exception("courier_entry not written")
        return False


def record_reveal(user, request, via: str) -> bool:
    """`user` got the contact of courier request `request` today. The owner seeing their own request is not a reveal."""
    from courier.models import CourierContactReveal

    try:
        if user is None or not getattr(user, "pk", None) or request is None or request.user_id == user.pk:
            return False
        with transaction.atomic():
            _row, created = CourierContactReveal.objects.get_or_create(
                user=user, request=request, day=timezone.localdate(), defaults={"via": via[:8]}
            )
        return created
    except IntegrityError:
        return False
    except Exception:  # noqa: BLE001 - counting never stops a page or the bot
        logger.exception("courier reveal not recorded")
        return False
