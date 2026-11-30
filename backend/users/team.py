"""Our own people, so growth numbers can leave them out (and PostHog gets `is_team`).

Team = users with `User.is_team` (set in Admin), the team accounts in adminyar.conf.TEAM_ACCOUNTS, every adminyar
AdminUser, and the usernames in PULSE_TEAM_USERNAMES (pulse.people.team_usernames). Cached for five minutes.
"""

from __future__ import annotations

from django.core.cache import cache

CACHE_KEY = "users:team"
CACHE_SECONDS = 300


def _load() -> tuple[set[int], set[str]]:
    from users.models import User

    ids: set[int] = set(User.objects.filter(is_team=True).values_list("telegram_user_id", flat=True))
    usernames: set[str] = set()
    try:
        from adminyar.conf import TEAM_ACCOUNTS

        ids |= set(TEAM_ACCOUNTS)
    except Exception:  # noqa: BLE001
        pass
    try:
        from adminyar.models import AdminUser

        ids |= set(AdminUser.objects.values_list("telegram_user_id", flat=True))
    except Exception:  # noqa: BLE001 - before adminyar's migrations
        pass
    try:
        from pulse.people import team_usernames

        usernames = team_usernames()
        if usernames:
            from django.db.models import Q

            match = Q()
            for name in usernames:
                match |= Q(telegram_username__iexact=name)
            ids |= set(User.objects.filter(match).values_list("telegram_user_id", flat=True))
    except Exception:  # noqa: BLE001
        pass
    return ids, usernames


def team() -> tuple[set[int], set[str]]:
    found = cache.get(CACHE_KEY)
    if found is None:
        found = _load()
        cache.set(CACHE_KEY, found, CACHE_SECONDS)
    return found


def team_ids() -> set[int]:
    return team()[0]


def is_team(telegram_user_id: int | None, username: str | None = None) -> bool:
    try:
        ids, usernames = team()
        return bool(telegram_user_id and int(telegram_user_id) in ids) or bool(username and username.lower().lstrip("@") in usernames)
    except Exception:  # noqa: BLE001 - a lookup never breaks the caller
        return False
