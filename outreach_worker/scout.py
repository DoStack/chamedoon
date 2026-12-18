"""Telegram side of the source scout: search, read (never write) and join. The backend plans and decides; this only does one task.

Same rules as groups.py: every Telegram error goes back as a word, nothing here works around a limit.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from datetime import datetime, timezone

from telethon import TelegramClient, errors, functions, types

from groups import LINK, _flood, _item, _public_group

SEARCH_LIMIT = 15
SEARCH_QUERIES_MAX = 30
READ_MESSAGES = 200
INVITE = re.compile(r"t\.me/(?:\+|joinchat/)([A-Za-z0-9_-]{10,40})")


def _task(task: dict) -> dict:
    try:
        data = json.loads(task.get("text") or "{}")
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


async def run_search(client: TelegramClient, task: dict) -> tuple[bool, dict, str]:
    plan = _task(task)
    found: dict[int, dict] = {}
    asked = 0
    for entry in plan.get("cities") or []:
        for query in entry.get("queries") or []:
            if asked >= SEARCH_QUERIES_MAX:
                break
            asked += 1
            try:
                result = await client(functions.contacts.SearchRequest(q=query, limit=SEARCH_LIMIT))
            except errors.FloodWaitError as exc:
                return bool(found), {"found": list(found.values())}, "" if found else _flood(exc)
            for chat in result.chats:
                if _public_group(chat) and chat.id not in found and getattr(chat, "megagroup", False):
                    found[chat.id] = {**_item(chat, via="search", city=entry.get("city") or ""), "query": query}
            await asyncio.sleep(random.uniform(2.5, 5))
    seen: set[str] = set()
    try:
        async for dialog in client.iter_dialogs(limit=60):
            if not getattr(dialog.entity, "megagroup", False):
                continue
            async for message in client.iter_messages(dialog.entity, limit=30):
                seen.update(name.lower() for name in LINK.findall(message.raw_text or ""))
            await asyncio.sleep(1.5)
    except errors.RPCError:
        pass
    return True, {"found": list(found.values()), "links": sorted(seen)[:60]}, ""


async def run_read(client: TelegramClient, task: dict) -> tuple[bool, dict, str]:
    """A public group is read without joining. A private one gives only its invite preview until a scout join made it readable."""
    spec = _task(task)
    username, digest, tg_id, joined = spec.get("username") or "", spec.get("invite_hash") or "", spec.get("tg_id"), bool(spec.get("joined"))
    try:
        if username:
            entity = await client.get_entity(username)
        elif joined and tg_id:
            entity = await client.get_entity(types.PeerChannel(tg_id))
        elif digest:
            invite = await client(functions.messages.CheckChatInviteRequest(digest))
            if isinstance(invite, types.ChatInviteAlready):
                entity = invite.chat
            else:
                return True, {"read": {"preview_only": True, "readable": False, "title": getattr(invite, "title", "") or "", "about": getattr(invite, "about", "") or "", "members": getattr(invite, "participants_count", 0) or 0, "messages": [], "pinned": [], "rights": {}}}, ""
        else:
            return False, {}, "not_found"
    except (errors.UsernameNotOccupiedError, errors.UsernameInvalidError, errors.InviteHashExpiredError, errors.InviteHashInvalidError, ValueError):
        return False, {}, "not_found"
    except errors.ChannelPrivateError:
        return False, {}, "private"
    except errors.FloodWaitError as exc:
        return False, {}, _flood(exc)
    if not isinstance(entity, types.Channel):
        return False, {}, "not_a_group"
    try:
        full = await client(functions.channels.GetFullChannelRequest(entity))
    except errors.FloodWaitError as exc:
        return False, {}, _flood(exc)
    except errors.RPCError as exc:
        return False, {}, (exc.message or type(exc).__name__)[:60]
    about = getattr(full.full_chat, "about", "") or ""
    pinned = []
    pinned_id = getattr(full.full_chat, "pinned_msg_id", None)
    if pinned_id:
        message = await client.get_messages(entity, ids=pinned_id)
        if message and message.raw_text:
            pinned.append(message.raw_text[:600])
    messages, links, forwards, invites = [], set(), set(), set()
    try:
        async for message in client.iter_messages(entity, limit=READ_MESSAGES):
            text = message.raw_text or ""
            fwd = ""
            origin = getattr(getattr(message, "fwd_from", None), "from_id", None)
            if isinstance(origin, types.PeerChannel):
                try:
                    source = await client.get_entity(origin)
                    fwd = getattr(source, "username", "") or ""
                except (errors.RPCError, ValueError):
                    fwd = ""
            if fwd:
                forwards.add(fwd.lower())
            if text:
                links.update(name.lower() for name in LINK.findall(text))
                invites.update(INVITE.findall(text))
            if text or fwd:
                messages.append({"text": text[:300], "date": message.date.isoformat() if message.date else "", "fwd": fwd})
    except errors.FloodWaitError as exc:
        return False, {}, _flood(exc)
    except errors.RPCError as exc:
        return False, {}, (exc.message or type(exc).__name__)[:60]
    rights = getattr(entity, "default_banned_rights", None)
    links.discard((entity.username or "").lower())
    return True, {
        "read": {
            "tg_id": entity.id,
            "title": entity.title,
            "about": about,
            "members": getattr(full.full_chat, "participants_count", 0) or 0,
            "pinned": pinned,
            "messages": messages,
            "readable": True,
            "rights": {"members_may_send": not bool(getattr(rights, "send_messages", False))},
            "links": sorted(links)[:40],
            "forwards": sorted(forwards)[:40],
            "invites": sorted(invites)[:20],
        }
    }, ""


async def run_join(client: TelegramClient, task: dict) -> tuple[bool, dict, str]:
    """Join a private group by its invite link. The caller (the backend) already checked the one-a-day cap and the account."""
    spec = _task(task)
    digest = spec.get("invite_hash") or ""
    if not digest:
        return False, {}, "not_found"
    try:
        update = await client(functions.messages.ImportChatInviteRequest(digest))
    except errors.InviteRequestSentError:
        return False, {}, "request_sent"
    except (errors.InviteHashExpiredError, errors.InviteHashInvalidError):
        return False, {}, "not_found"
    except errors.UserAlreadyParticipantError:
        return True, {}, ""
    except errors.UsersTooMuchError:
        return False, {}, "full"
    except (errors.FloodWaitError, errors.PeerFloodError) as exc:
        return False, {}, _flood(exc)
    except errors.RPCError as exc:
        return False, {}, (exc.message or type(exc).__name__)[:60]
    chats = getattr(update, "chats", None) or []
    return True, {"tg_id": chats[0].id if chats else None}, ""


async def run_task(client: TelegramClient, task: dict) -> tuple[bool, dict, str]:
    kind = task["kind"]
    if kind == "scout_search":
        return await run_search(client, task)
    if kind == "scout_read":
        return await run_read(client, task)
    if kind == "scout_join":
        return await run_join(client, task)
    return False, {}, "unknown_kind"
