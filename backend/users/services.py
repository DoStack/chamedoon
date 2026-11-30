from __future__ import annotations

from datetime import datetime

from django.db import transaction
from django.utils import timezone

from item_requests.models import ItemRequest, RequestStatus
from users.models import BotStart, User
from users.telegram import TelegramIdentity


def is_blocked(identity: TelegramIdentity) -> bool:
    """Ask this before upserting: the upsert claims shadow requests, which a blocked person must not get."""
    return User.objects.filter(telegram_user_id=identity.telegram_user_id, is_active=False).exists()


def upsert_telegram_user(identity: TelegramIdentity) -> User:
    user, _created = User.objects.update_or_create(
        telegram_user_id=identity.telegram_user_id,
        defaults={
            "telegram_username": identity.telegram_username,
            "first_name": identity.first_name,
            "last_name": identity.last_name,
        },
    )
    claim_shadow_users(user)
    return user


def mark_market_extracted(user: User) -> User:
    if user.from_market:
        return user
    user.from_market = True
    user.save(update_fields=["from_market", "updated_at"])
    return user


def record_bot_start(
    identity: TelegramIdentity,
    *,
    payload: str = "",
    started_at: datetime | None = None,
    bot: str = "courier",
    source: str = "",
) -> BotStart:
    user = upsert_telegram_user(identity)
    when = started_at or timezone.now()
    event = BotStart.objects.create(
        user=user,
        telegram_user_id=identity.telegram_user_id,
        payload=(payload or "").strip()[:64],
        bot=bot,
        source=(source or "")[:32],
        started_at=when,
    )
    fields = ["start_count", "last_started_at", "updated_at"]
    if user.first_started_at is None:
        user.first_started_at = when
        fields.append("first_started_at")
    user.last_started_at = when
    user.start_count += 1
    user.save(update_fields=fields)
    return event


def claim_shadow_users(user: User) -> int:
    """Move requests imported under this person's @username onto their real account."""
    from matching.contact import SYNTHETIC_TELEGRAM_USER_ID, is_person_username, is_shadow_user

    username = (user.telegram_username or "").strip()
    if is_shadow_user(user) or not is_person_username(username):
        return 0
    shadows = list(
        User.objects.filter(
            telegram_user_id__gte=SYNTHETIC_TELEGRAM_USER_ID,
            telegram_username__iexact=username,
        ).exclude(pk=user.pk)
    )
    moved = sum(merge_shadow_user(shadow, user) for shadow in shadows)
    if shadows:
        mark_market_extracted(user)
    return moved


@transaction.atomic
def merge_shadow_user(shadow: User, user: User) -> int:
    from matching.contact import is_shadow_user
    from matching.models import OPEN_MATCH_STATUSES, Match, MatchStatus

    if shadow.pk == user.pk or not is_shadow_user(shadow) or is_shadow_user(user):
        return 0
    moved = ItemRequest.objects.filter(user=shadow).update(user=user)
    Match.objects.filter(initiated_by=shadow).update(initiated_by=user)
    shadow.telegram_username = None
    shadow.is_active = False
    shadow.save(update_fields=["telegram_username", "is_active", "updated_at"])
    Match.objects.filter(
        demand_request__user=user,
        supply_request__user=user,
        status__in=OPEN_MATCH_STATUSES,
    ).update(status=MatchStatus.EXPIRED)
    return moved


@transaction.atomic
def deactivate_user(user: User) -> User:
    user.is_active = False
    user.save(update_fields=["is_active", "updated_at"])
    from item_requests.services import cancel_item_request

    active = list(ItemRequest.objects.filter(user=user, status=RequestStatus.ACTIVE))
    for item_request in active:
        cancel_item_request(item_request)
    return user


@transaction.atomic
def activate_user(user: User) -> User:
    user.is_active = True
    user.save(update_fields=["is_active", "updated_at"])
    return user
