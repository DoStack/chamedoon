"""Live listener of the group agent (Group Scout): people who answer one of our group messages, or @mention our account.

The worker only reports what it saw; the backend decides every limit, writes the answer and hands it out later as a
normal reply task (30 s to 4 min after, one per person). The account says nothing from here.
"""

from __future__ import annotations

import asyncio
import logging

from telethon import TelegramClient, errors, events, utils
from telethon.tl.types import User

import api_client

logger = logging.getLogger(__name__)

ACCOUNTS = frozenset({"sara", "saeid"})
_listening: set[int] = set()


def payload(name: str, chat_tg_id: int, message, sender, *, mention: bool) -> dict:
    """What the backend needs about one message; a plain dict so it can be tested without Telegram."""
    reply = getattr(message, "reply_to", None)
    return {
        "live": True,
        "account": name,
        "chat_tg_id": int(chat_tg_id),
        "message_id": int(message.id),
        "user_id": int(sender.id),
        "username": getattr(sender, "username", None) or "",
        "is_bot": bool(getattr(sender, "bot", False)),
        "text": (getattr(message, "raw_text", "") or "")[:1000],
        "reply_to_id": int(reply.reply_to_msg_id) if reply is not None and getattr(reply, "reply_to_msg_id", None) else None,
        "mention": mention,
    }


def listen(client: TelegramClient, name: str) -> None:
    """Start once per connected client; a reconnect makes a new client and listens again."""
    if name not in ACCOUNTS or id(client) in _listening:
        return
    _listening.add(id(client))

    @client.on(events.NewMessage(incoming=True))
    async def on_message(event) -> None:
        try:
            if not event.is_group:
                return
            mention = bool(getattr(event.message, "mentioned", False))
            if not mention and event.is_reply:
                replied = await event.get_reply_message()
                if replied is None or not getattr(replied, "out", False):
                    return
            elif not mention:
                return
            sender = await event.get_sender()
            if not isinstance(sender, User):
                return
            chat_tg_id = utils.resolve_id(int(event.chat_id))[0]
            sent = await asyncio.to_thread(api_client.group_question, **payload(name, chat_tg_id, event.message, sender, mention=mention))
            logger.info("%s heard %s in chat %s: %s", name, "a mention" if mention else "a reply to us", chat_tg_id, (sent or {}).get("reason") or "answer queued")
        except (api_client.OutreachApiError, errors.RPCError):
            logger.exception("%s could not report a group message", name)

    logger.info("%s listens for replies and mentions in its groups.", name)
