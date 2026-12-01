"""Effective Chamedoon Home configuration: the admin settings row first, then the server environment."""

from __future__ import annotations

import re

from django.conf import settings

from home.models import HomeSettings

MAX_LOOKBACK_DAYS = 30
MAX_REVIEW_BATCH = 100
MAX_MEDIA_BATCH = 60
# Same wording as api.config_check.missing_message, so the cron JSON names the setting to add.
BOT_TOKEN_MISSING = "missing env: HOME_BOT_TOKEN (or the bot token in Home settings)"


def row() -> HomeSettings:
    return HomeSettings.load()


def contact_gate_on() -> bool:
    return row().contact_gate_on


def web_login_on() -> bool:
    return row().web_login_on


def email_login_on() -> bool:
    return row().email_login_on


def channel_v2_on() -> bool:
    return row().channel_v2


def bot_v2_for(telegram_user_id: int | None) -> bool:
    """Housing bot v2 is open to everyone with the flag on, otherwise only to the allowlist."""
    settings_row = row()
    if settings_row.bot_v2:
        return True
    listed = {part.strip() for part in re.split(r"[,\s]+", settings_row.bot_v2_allowlist or "") if part.strip()}
    return bool(telegram_user_id) and str(telegram_user_id) in listed


def ai_search_ready() -> bool:
    current = row()
    return current.ai_search_enabled and not current.ai_search_emergency_stop


def assistant_on() -> bool:
    """The housing bot's AI conversation. The emergency stop for AI search stops it too."""
    current = row()
    return current.assistant_on and not current.ai_search_emergency_stop


def search_model() -> str:
    return row().search_model.strip() or "gpt-5-mini"


def ai_search_user_cap() -> int:
    return max(1, row().ai_search_user_cap or 30)


def ai_search_global_cap() -> int:
    return max(1, row().ai_search_global_cap or 1500)


def ai_search_timeout_seconds() -> int:
    return max(1, min(30, row().ai_search_timeout_seconds or 6))


def search_log_retention_days() -> int:
    return max(1, row().search_log_retention_days or 90)


def admin_v3_on() -> bool:
    return row().admin_v3


def review_gate_on() -> bool:
    return row().review_gate_on


def listed_ids(text: str | None) -> set[str]:
    """The Telegram ids in an allowlist field. Anything else in it is nobody."""
    return {part for part in re.split(r"[,\s]+", text or "") if part.isdigit()}


def _listed(text: str | None, telegram_user_id: int | None) -> bool:
    return bool(telegram_user_id) and str(telegram_user_id) in listed_ids(text)


def qa_user(telegram_user_id: int | None) -> bool:
    """Someone trying the switched-off features on production. Nothing a person off this list sees may depend on it."""
    return _listed(row().qa_user_ids, telegram_user_id)


def inbox_may_write() -> bool:
    """Whether any inbox line can be written: for everyone, or for someone on `qa_user_ids`."""
    current = row()
    return current.account_api_on or bool(listed_ids(current.qa_user_ids))


def feature_for(name: str, telegram_user_id: int | None) -> bool:
    """A HomeSettings switch as this person gets it."""
    return bool(getattr(row(), name)) or qa_user(telegram_user_id)


def qa_overrides(telegram_user_id: int | None) -> dict | None:
    """What this person's meta says differently. None for everyone else, so their answer does not change. Sending stays
    with `alerts_enabled`: `alerts_on` here opens the screens, and no alert goes out because of it."""
    if not qa_user(telegram_user_id):
        return None
    return {"features": {"alerts": True, "account": True, "posting": True, "smart_posting": True, "map": True}, "text_search_on": True, "alerts_on": True}


def miniapp_v2_for(telegram_user_id: int | None) -> bool:
    """The new Mini App is open to everyone with the flag on, otherwise only to the allowlist."""
    settings_row = row()
    return settings_row.miniapp_v2 or _listed(settings_row.miniapp_v2_allowlist, telegram_user_id) or qa_user(telegram_user_id)


def _env(name: str, default: str = "") -> str:
    return (getattr(settings, name, default) or default).strip()


def home_enabled() -> bool:
    return bool(getattr(settings, "HOME_ENABLED", True)) and row().enabled


def step_enabled(step: str) -> bool:
    current = row()
    if not (getattr(settings, "HOME_ENABLED", True) and current.enabled):
        return False
    if step == "ingest":
        return current.ingest_enabled
    if step == "review":
        return current.review_enabled
    if step == "media":
        return current.media_enabled
    if step == "vision":
        return current.vision_enabled or bool(getattr(settings, "HOME_VISION_ENABLED", False))
    if step == "publish":
        return current.publish_enabled
    if step == "alerts":
        return current.alerts_enabled
    if step == "freshness":
        return current.freshness_enabled
    return True


def lookback_days() -> int:
    return max(1, min(MAX_LOOKBACK_DAYS, row().lookback_days or MAX_LOOKBACK_DAYS))


def review_batch() -> int:
    return max(1, min(MAX_REVIEW_BATCH, row().review_batch or 60))


def media_batch() -> int:
    return max(1, min(MAX_MEDIA_BATCH, row().media_batch or 30))


def review_model() -> str:
    return row().review_model.strip() or _env("HOME_REVIEW_MODEL") or "gpt-5-mini"


def review_workers() -> int:
    return max(1, min(16, row().review_workers or 8))


def vision_model() -> str:
    return row().vision_model.strip() or _env("HOME_VISION_MODEL")


def storage_values() -> dict:
    """Backend plus every R2 value, the admin row winning over the environment."""
    current = row()
    return {
        "backend": current.media_backend.strip() or _env("HOME_MEDIA_BACKEND").lower(),
        "account_id": current.r2_account_id.strip() or _env("R2_ACCOUNT_ID"),
        "access_key": current.r2_access_key_id.strip() or _env("R2_ACCESS_KEY_ID"),
        "secret_key": current.r2_secret_access_key.strip() or _env("R2_SECRET_ACCESS_KEY"),
        "bucket": current.r2_bucket.strip() or _env("HOME_MEDIA_BUCKET"),
        "public_base": current.r2_public_base.strip() or _env("HOME_MEDIA_PUBLIC_BASE"),
    }


def missing_storage_values() -> list[str]:
    values = storage_values()
    if values["backend"] != "r2":
        return []
    labels = {
        "account_id": "R2 account id",
        "access_key": "R2 access key id",
        "secret_key": "R2 secret access key",
        "bucket": "R2 bucket",
        "public_base": "R2 public URL",
    }
    return [label for key, label in labels.items() if not values[key]]


def bot_token() -> str:
    """The housing bot's token: Home settings first, then HOME_BOT_TOKEN. Never the courier bot's token."""
    return row().bot_token.strip() or _env("HOME_BOT_TOKEN")


def bot_username() -> str:
    """Username of the housing bot, for the Mini App links under each post."""
    return (row().bot_username.strip() or _env("HOME_BOT_USERNAME") or "chamedoon_home_bot").lstrip("@")


def mini_app_link(listing_id: int | None = None, *, start: str = "") -> str:
    """The housing Mini App: a given start parameter (see home/deeplink.py), else `home_<id>` or `home`."""
    start = start or (f"home_{listing_id}" if listing_id else "home")
    return f"https://t.me/{bot_username()}?startapp={start}"


def bot_start_link(start: str) -> str:
    """A chat with the housing bot that opens with /start <start>. No payload: the plain chat, never an empty `start=`."""
    return f"https://t.me/{bot_username()}?start={start}" if start else f"https://t.me/{bot_username()}"


def publish_batch() -> int:
    return max(1, min(10, row().publish_batch or 5))


def publish_window_days() -> int:
    return max(1, min(30, row().publish_window_days or 3))


def publish_daily_cap() -> int:
    return max(1, min(200, row().publish_daily_cap or 40))


def publish_phone() -> bool:
    return row().publish_phone


def publish_blocker() -> str:
    """Why posting cannot run now, or an empty string."""
    if not home_enabled():
        return "Chamedoon Home is switched off in Home settings"
    if not row().publish_enabled:
        return "publishing is switched off in Home settings"
    if not bot_token():
        return BOT_TOKEN_MISSING
    from home.models import HomeChannel

    if not HomeChannel.objects.filter(enabled=True).exists():
        return "no housing channel is switched on"
    return ""


def publish_ready() -> bool:
    return not publish_blocker()


def alerts_daily_cap() -> int:
    return max(1, min(50, row().alerts_daily_cap or 10))


def webhook_secret() -> str:
    """Secret Telegram echoes in X-Telegram-Bot-Api-Secret-Token: Home settings first, then HOME_WEBHOOK_SECRET."""
    return row().webhook_secret.strip() or _env("HOME_WEBHOOK_SECRET")


def alert_start_link(country: str = "", city: str = "") -> str:
    """Deep link that opens the alert setup in the housing bot, city pre-filled: ?start=alert_home_<cc>_<city>."""
    from home.alerts import city_slug

    parts = ["alert_home"]
    if country:
        parts.append(country.lower())
        if city:
            parts.append(city_slug(city))
    return f"https://t.me/{bot_username()}?start={'_'.join(parts)}"


def alerts_blocker() -> str:
    """Why alerts cannot go out now, or an empty string."""
    if not home_enabled():
        return "Chamedoon Home is switched off in Home settings"
    if not row().alerts_enabled:
        return "alerts are switched off in Home settings"
    if not bot_token():
        return BOT_TOKEN_MISSING
    return ""


def expire_offer_days() -> int:
    return max(3, min(90, row().expire_offer_days or 14))


def expire_wanted_days() -> int:
    return max(3, min(90, row().expire_wanted_days or 21))


def confirm_after_days() -> int:
    return max(1, min(60, row().confirm_after_days or 7))


def owner_checks_enabled() -> bool:
    """«هنوز موجوده؟» DMs to owners: only with Home on, the freshness step on and its own switch on (off by default)."""
    return step_enabled("freshness") and row().owner_checks_enabled


def join_gate_poster_on() -> bool:
    return row().join_gate_poster
