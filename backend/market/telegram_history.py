"""Read listing groups with a member Telegram account.

Public t.me/s/ pages miss the private groups where the ads are posted. Prefer
MARKET_TG_API_ID, MARKET_TG_API_HASH, and MARKET_TG_SESSION so the account that
is already in the groups is used. If those are empty, fall back to the outreach
session. One connection per extract run, then disconnect. Extract runs at
02:00 UTC and the send crons start at 07:00 UTC, so the two sessions are not
opened together.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import timezone as dt_timezone

from django.conf import settings
from django.utils.timezone import is_naive, make_aware

from market.poster import KIND_PERSON, KIND_UNKNOWN, read_poster

logger = logging.getLogger(__name__)

DEVICE_MODEL = "Chamedoon Outreach (server)"
MARKET_DEVICE_MODEL = "Chamedoon Market (server)"
PAGE_SIZE = 30
PAGE_TIMEOUT_SECONDS = 12


def history_credentials() -> tuple[int, str, str, str] | None:
    """Return api id, api hash, session, and device model for the group reader."""
    market_id = int(getattr(settings, "MARKET_TG_API_ID", 0) or 0)
    market_hash = (getattr(settings, "MARKET_TG_API_HASH", "") or "").strip()
    market_session = (getattr(settings, "MARKET_TG_SESSION", "") or "").strip()
    if market_id and market_hash and market_session:
        return market_id, market_hash, market_session, MARKET_DEVICE_MODEL
    outreach_id = int(getattr(settings, "OUTREACH_TG_API_ID", 0) or 0)
    outreach_hash = (getattr(settings, "OUTREACH_TG_API_HASH", "") or "").strip()
    outreach_session = (getattr(settings, "OUTREACH_TG_SESSION", "") or "").strip()
    if outreach_id and outreach_hash and outreach_session:
        return outreach_id, outreach_hash, outreach_session, DEVICE_MODEL
    return None


def source_readers() -> dict[str, str]:
    """Map a source key to the name of the member account that reads it instead of the main reader."""
    raw = (getattr(settings, "MARKET_SOURCE_READERS", "") or "").strip()
    readers: dict[str, str] = {}
    for item in raw.split(","):
        key, _, name = item.partition(":")
        key, name = key.strip().lstrip("@"), name.strip().lower()
        if key and name:
            readers[key] = name
    return readers


def reader_credentials(name: str) -> tuple[int, str, str] | None:
    """api id, api hash and session of a named reader, or None when its session is not set."""
    suffix = name.strip().upper()

    def value(key: str) -> str:
        return str(getattr(settings, key, "") or os.environ.get(key, "") or "").strip()

    session = value(f"MARKET_TG_SESSION_{suffix}")
    api_id = int(value(f"MARKET_TG_API_ID_{suffix}") or getattr(settings, "MARKET_TG_API_ID", 0) or 0)
    api_hash = value(f"MARKET_TG_API_HASH_{suffix}") or (getattr(settings, "MARKET_TG_API_HASH", "") or "").strip()
    if session and api_id and api_hash:
        return api_id, api_hash, session
    return None


def history_configured() -> bool:
    return history_credentials() is not None


def market_invite_sources() -> dict[str, str]:
    """Map a stable channel key to a t.me/joinchat or t.me/+ hash. Admin → Market sources wins over settings."""
    from market.models import MarketSourceKind, source_rows

    rows = source_rows()
    if rows is not None:
        return {row.username: row.invite_hash for row in rows if row.kind == MarketSourceKind.GROUP and row.reads}
    return settings_invite_sources()


def settings_invite_sources() -> dict[str, str]:
    """MARKET_SOURCE_INVITES as a map of key to invite hash."""
    raw = (getattr(settings, "MARKET_SOURCE_INVITES", "") or "").strip()
    sources: dict[str, str] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        if ":" in item:
            key, invite = item.split(":", 1)
        else:
            invite = item
            key = f"invite-{invite[:12]}"
        key = key.strip().lstrip("@")
        invite = invite.strip().replace("https://t.me/joinchat/", "").replace("https://t.me/+", "").lstrip("+")
        if key and invite:
            sources[key] = invite
    return sources


def message_to_raw(channel_username: str, message, *, public_username: str = "", chat_id: int | None = None) -> dict | None:
    if getattr(message, "action", None):
        return None
    message_id = getattr(message, "id", None)
    posted_at = getattr(message, "date", None)
    if not message_id or posted_at is None:
        return None
    text = (getattr(message, "message", None) or "").strip()
    if not text:
        return None
    if is_naive(posted_at):
        posted_at = make_aware(posted_at, dt_timezone.utc)
    sender = getattr(message, "sender", None)
    author_username = ((getattr(sender, "username", None) or "") if sender is not None else "").strip().lstrip("@")
    if author_username.lower() == (public_username or channel_username).lower():
        author_username = ""
    poster = read_poster(message, chat_id=chat_id)
    if poster["poster_kind"] not in {KIND_PERSON, KIND_UNKNOWN}:
        # A bot or a channel's name is not a way to reach anyone.
        author_username = ""
    first = (getattr(sender, "first_name", None) or "") if sender is not None else ""
    last = (getattr(sender, "last_name", None) or "") if sender is not None else ""
    author_name = " ".join(part for part in (first.strip(), last.strip()) if part)
    if not author_name:
        author_name = (getattr(message, "post_author", None) or "").strip()
    return {
        "channel_username": channel_username,
        "telegram_message_id": int(message_id),
        "posted_at": posted_at,
        "text": text,
        "views": getattr(message, "views", None),
        "has_photo": bool(getattr(message, "photo", None)),
        "author_username": author_username[:64],
        "author_name": author_name[:128],
        "source_url": _message_url(public_username, chat_id, int(message_id), channel_username),
        **poster,
    }


def _message_url(public_username: str, chat_id: int | None, message_id: int, channel_username: str) -> str:
    if public_username:
        return f"https://t.me/{public_username.lstrip('@')}/{message_id}"
    if chat_id:
        return f"https://t.me/c/{int(chat_id)}/{message_id}"
    return f"https://t.me/{channel_username}/{message_id}"


class HistoryReader:
    """One logged-in client for every source in a single extract run."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._client = None
        # Other member accounts, by reader name, for the sources in MARKET_SOURCE_READERS.
        self._readers: dict = {}
        self._entities: dict = {}
        self._labels: dict[str, tuple[str, int | None]] = {}
        self._errors: dict[str, str] = {}
        self._opened = False
        # Invite map read once, outside the event loop: it can come from the database, and Django refuses
        # database calls from async code (SynchronousOnlyOperation), which broke every group read since 2026-11-11.
        self._invite_cache: dict[str, str] | None = None
        # Seconds Telegram asked this account to wait (FloodWait), and for which request. Once set, the run reads nothing more:
        # every further call would be refused too, and calling through a wait is what keeps it long.
        self.flood_wait = 0
        self.flood_request = ""

    def open(self) -> None:
        self._invite_cache = self._invites()
        self._loop.run_until_complete(self._open())
        self._opened = True

    def close(self) -> None:
        try:
            if self._client is not None and not self._loop.is_closed():
                self._loop.run_until_complete(self._close())
        except Exception:
            logger.exception("Telegram history disconnect failed")
        finally:
            self._client = None
            self._readers = {}
            if not self._loop.is_closed():
                self._loop.close()

    def page(self, username: str, before: int | None) -> list | None:
        if not self._opened:
            return None
        return self._loop.run_until_complete(self._page(username, before))

    def error_for(self, username: str) -> str:
        return self._errors.get(username, "")

    def messages(self, username: str, ids: list[int]) -> list:
        """The messages with these ids, None for one that is gone. Telegram's errors, FloodWait included, reach the caller."""
        return self._loop.run_until_complete(self._messages(username, ids))

    async def _messages(self, username: str, ids: list[int]) -> list:
        entity = await self._entity(username)
        if entity is None:
            raise LookupError(self._errors.get(username) or "source not readable")
        found = await asyncio.wait_for(self._client_for(username).get_messages(entity, ids=list(ids)), timeout=PAGE_TIMEOUT_SECONDS)
        return list(found)

    def clients(self) -> list:
        """Every connected client: the main reader first."""
        return [client for client in (self._client, *self._readers.values()) if client is not None]

    def _client_for(self, username: str):
        """The client that is a member of this source: its own reader when one is set and connected, else the main one."""
        name = source_readers().get(username)
        return self._readers.get(name, self._client) if name else self._client

    def chat_id(self, username: str) -> int | None:
        return self._labels.get(username, ("", None))[1]

    def _invites(self) -> dict[str, str]:
        return market_invite_sources()

    def _known_invites(self) -> dict[str, str]:
        """The invite map taken in open(). Async code uses this, never _invites(), which may query the database."""
        return self._invite_cache if self._invite_cache is not None else self._invites()

    async def _open(self) -> None:
        from telethon import TelegramClient
        from telethon.sessions import StringSession

        credentials = history_credentials()
        if credentials is None:
            raise RuntimeError("telegram session is not configured")
        api_id, api_hash, session_value, device_model = credentials
        session = StringSession(session_value)
        self._client = TelegramClient(
            session,
            api_id,
            api_hash,
            device_model=device_model,
            connection_retries=1,
            retry_delay=1,
            timeout=8,
        )
        await self._client.connect()
        if not await self._client.is_user_authorized():
            raise RuntimeError("telegram session is not authorized")
        for name in sorted(set(source_readers().values())):
            await self._open_reader(name)

    async def _open_reader(self, name: str) -> None:
        """Connect one extra reader. A missing or broken session leaves its sources on the main reader."""
        from telethon import TelegramClient
        from telethon.sessions import StringSession

        credentials = reader_credentials(name)
        if credentials is None:
            logger.warning("Telegram reader %s has no session (MARKET_TG_SESSION_%s); its sources use the main reader", name, name.upper())
            return
        api_id, api_hash, session_value = credentials
        client = TelegramClient(
            StringSession(session_value),
            api_id,
            api_hash,
            device_model=MARKET_DEVICE_MODEL,
            connection_retries=1,
            retry_delay=1,
            timeout=8,
        )
        try:
            await client.connect()
            if not await client.is_user_authorized():
                raise RuntimeError("session is not authorized")
        except Exception as exc:
            logger.error("Telegram reader %s not opened: %s", name, exc)
            try:
                await client.disconnect()
            except Exception:
                pass
            return
        self._readers[name] = client

    async def _close(self) -> None:
        for client in self._readers.values():
            try:
                await client.disconnect()
            except Exception:
                logger.exception("Telegram reader disconnect failed")
        await self._client.disconnect()

    async def _page(self, username: str, before: int | None) -> list | None:
        if username in self._errors and username not in self._entities:
            return None
        if self.flood_wait:
            self._errors[username] = f"not read: Telegram asked to wait {self.flood_wait} s ({self.flood_request})"
            return None
        try:
            entity = await self._entity(username)
            if entity is None:
                return None
            try:
                return await self._read(username, entity, before)
            except Exception as exc:
                if not _is_private(exc) or username in self._known_invites():
                    raise
                from telethon.tl.functions.channels import JoinChannelRequest

                await self._client_for(username)(JoinChannelRequest(entity))
                logger.info("Joined Telegram source @%s", username)
                return await self._read(username, entity, before)
        except Exception as exc:
            self._errors[username] = str(exc)[:500]
            self._entities.pop(username, None)
            seconds = flood_seconds(exc)
            if seconds:
                self.flood_wait = max(self.flood_wait, seconds)
                self.flood_request = type(getattr(exc, "request", None)).__name__ if getattr(exc, "request", None) is not None else ""
                logger.error("telegram_flood_wait source=%s seconds=%s request=%s", username, seconds, self.flood_request or "-")
            else:
                logger.warning("Telegram history failed for %s: %s", username, exc)
            self._failed(username, exc)
            return None

    def _failed(self, username: str, exc: Exception) -> None:
        """Hook for subclasses that keep state per source."""

    async def _entity(self, username: str):
        entity = self._entities.get(username)
        if entity is not None:
            return entity
        entity = await self._resolve(username)
        if entity is None:
            logger.warning("Telegram history skipped %s: %s", username, self._errors.get(username, "unavailable"))
            return None
        self._entities[username] = entity
        return entity

    async def _read(self, username: str, entity, before: int | None) -> list:
        public_username, chat_id = self._labels[username]
        kwargs = {"limit": PAGE_SIZE}
        if before:
            kwargs["offset_id"] = int(before)
        messages = await asyncio.wait_for(
            self._client_for(username).get_messages(entity, **kwargs),
            timeout=PAGE_TIMEOUT_SECONDS,
        )
        posts = []
        for message in messages:
            raw = message_to_raw(
                username,
                message,
                public_username=public_username,
                chat_id=chat_id,
            )
            if raw is not None:
                posts.append(raw)
        return posts

    async def _resolve(self, username: str):
        from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest
        from telethon.tl.types import Channel, Chat, ChatInviteAlready, User

        client = self._client_for(username)
        invites = self._known_invites()
        if username in invites:
            checked = await client(CheckChatInviteRequest(invites[username]))
            if isinstance(checked, ChatInviteAlready):
                entity = checked.chat
            else:
                updates = await client(ImportChatInviteRequest(invites[username]))
                chats = list(getattr(updates, "chats", None) or [])
                if not chats:
                    self._errors[username] = "join did not return a chat; an admin may need to approve the account"
                    return None
                entity = chats[0]
                logger.info("Joined Telegram source %s", username)
        else:
            entity = await client.get_entity(username)
            if isinstance(entity, User):
                self._errors[username] = "not a group or channel"
                return None
        if not isinstance(entity, (Channel, Chat)):
            self._errors[username] = "not a group or channel"
            return None
        public_username = (getattr(entity, "username", None) or "").strip().lstrip("@")
        chat_id = getattr(entity, "id", None)
        self._labels[username] = (public_username, int(chat_id) if chat_id else None)
        return entity


def flood_seconds(exc: Exception) -> int:
    """Seconds of a Telegram FloodWait (or premium flood wait), 0 for any other error."""
    if "Flood" not in type(exc).__name__:
        return 0
    try:
        return max(1, int(getattr(exc, "seconds", 0) or 0))
    except (TypeError, ValueError):
        return 1


def _is_private(exc: Exception) -> bool:
    name = type(exc).__name__
    return name in {"ChannelPrivateError", "ChatForbiddenError", "ChannelInvalidError"}
