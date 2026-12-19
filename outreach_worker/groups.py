"""Telegram side of the group agent. The backend plans every task and checks every limit; this file only does one task.

Each `run_*` returns (ok, data, error). Nothing here decides anything and nothing works around a ban, a limit or a
deletion: a Telegram error is reported as a word and the backend decides what it means.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from datetime import datetime, timezone

from telethon import TelegramClient, errors, functions, types

import api_client
import grouplisten

logger = logging.getLogger("chamedoon.outreach.groups")

GROUP_POLL_SECONDS = 300
TASKS_PER_POLL = 2
SEARCH_LIMIT = 15  # results per query
SEARCH_QUERIES_MAX = 40
SAMPLE_MESSAGES = 200
MENTION = re.compile(r"@([A-Za-z][A-Za-z0-9_]{4,31})")
ADDLIST = re.compile(r"t\.me/addlist/([A-Za-z0-9_-]{6,})")
WEB_TEXT_MAX = 200000
LINK = re.compile(r"(?:https?://)?t\.me/([A-Za-z][A-Za-z0-9_]{4,31})(?![A-Za-z0-9_/])")


def _flood(exc: Exception) -> str:
    seconds = getattr(exc, "seconds", 0) or 0
    return f"flood:{type(exc).__name__}:{seconds}"[:60]


def _public_group(chat) -> bool:
    return isinstance(chat, types.Channel) and bool(getattr(chat, "username", None))


def _item(chat, *, via: str, city: str = "") -> dict:
    return {
        "username": chat.username or "",
        "tg_id": chat.id,
        "title": chat.title or "",
        "members": getattr(chat, "participants_count", None) or 0,
        "megagroup": bool(getattr(chat, "megagroup", False)),
        "member": not getattr(chat, "left", True),
        "via": via[:80],
        "city": city,
    }


async def run_search(client: TelegramClient, task: dict) -> tuple[bool, dict, str]:
    """Public groups by city and Persian words, plus public links seen in the groups this account already is in."""
    try:
        plan = json.loads(task.get("text") or "{}")
    except ValueError:
        plan = {}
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
                return bool(found), {"found": list(found.values())}, _flood(exc) if not found else ""
            for chat in result.chats:
                if _public_group(chat) and chat.id not in found:
                    found[chat.id] = _item(chat, via=f"search: {query}", city=entry.get("city") or "")
            await asyncio.sleep(random.uniform(2.5, 5))
    # links people post inside the groups we are already in
    seen: set[str] = set()
    try:
        async for dialog in client.iter_dialogs(limit=60):
            if not getattr(dialog.entity, "megagroup", False):
                continue
            async for message in client.iter_messages(dialog.entity, limit=30):
                for name in LINK.findall(message.raw_text or ""):
                    seen.add(name.lower())
            await asyncio.sleep(1.5)
    except errors.RPCError:
        pass
    known = {item["username"].lower() for item in found.values()}
    for name in sorted(seen - known)[:40]:
        found[-len(found) - 1] = {"username": name, "via": "link seen in a group of ours", "megagroup": True, "found_by": "dialogs"}
    return True, {"found": list(found.values())}, ""


async def _entity(client: TelegramClient, task: dict):
    group = task.get("group") or {}
    key = group.get("username") or group.get("tg_id")
    entity = await client.get_entity(key)
    if not isinstance(entity, types.Channel):
        # a user or a small basic group: not a place we read or join (a seed name can turn out to be a person)
        raise ValueError("not a channel or supergroup")
    return entity


async def run_read(client: TelegramClient, task: dict) -> tuple[bool, dict, str]:
    """Description, pinned message, rules, a sample of messages and the admins. Reads a public group without joining."""
    try:
        entity = await _entity(client, task)
    except (errors.UsernameNotOccupiedError, errors.UsernameInvalidError, ValueError):
        return False, {}, "not_found"
    except errors.ChannelPrivateError:
        return False, {}, "private"
    except errors.FloodWaitError as exc:
        return False, {}, _flood(exc)
    full = await client(functions.channels.GetFullChannelRequest(entity))
    about = getattr(full.full_chat, "about", "") or ""
    pinned_id = getattr(full.full_chat, "pinned_msg_id", None)
    pinned = ""
    if pinned_id:
        message = await client.get_messages(entity, ids=pinned_id)
        pinned = (getattr(message, "raw_text", "") or "") if message else ""
    sample, links, recent, mentions, forwards, addlists, last_ts = [], set(), 0, set(), set(), set(), 0.0
    cutoff = datetime.now(timezone.utc).timestamp() - 86400
    try:
        async for message in client.iter_messages(entity, limit=SAMPLE_MESSAGES):
            text = message.raw_text or ""
            if text:
                sample.append(text[:400])
                links.update(name.lower() for name in LINK.findall(text))
                mentions.update(name.lower() for name in MENTION.findall(text))
                addlists.update(ADDLIST.findall(text))
            fwd = getattr(message, "forward", None)
            fchat = getattr(fwd, "chat", None) if fwd else None
            if getattr(fchat, "username", None):
                forwards.add(fchat.username.lower())
            if message.date:
                stamp = message.date.timestamp()
                last_ts = max(last_ts, stamp)
                if stamp >= cutoff:
                    recent += 1
    except errors.RPCError as exc:
        return False, {}, (exc.message or type(exc).__name__)[:60]
    admins = []
    try:
        async for user in client.iter_participants(entity, filter=types.ChannelParticipantsAdmins, limit=20):
            if user.bot or user.deleted:
                continue
            admins.append({"username": user.username or "", "user_id": user.id, "creator": isinstance(getattr(user, "participant", None), types.ChannelParticipantCreator)})
    except errors.RPCError:
        pass  # a large group may hide its admins; the backend then has nobody to ask
    own = (entity.username or "").lower()
    for bucket in (links, mentions, forwards):
        bucket.discard(own)
    rights = getattr(entity, "default_banned_rights", None)
    can_send = not bool(getattr(rights, "send_messages", False))
    return True, {
        "tg_id": entity.id,
        "title": entity.title,
        "about": about,
        "members": getattr(full.full_chat, "participants_count", 0) or 0,
        "megagroup": bool(getattr(entity, "megagroup", False)),
        "msgs_24h": recent,
        "rules_text": f"{about}\n\n{pinned}".strip(),
        "sample": sample,
        "member": not getattr(entity, "left", True),
        "admins": admins,
        "links": sorted(links)[:30],
        "mentions": sorted(mentions - links)[:30],
        "forwards": sorted(forwards)[:20],
        "addlists": sorted(addlists)[:10],
        "can_send": can_send,
        "last_msg_days": round((datetime.now(timezone.utc).timestamp() - last_ts) / 86400, 1) if last_ts else None,
    }, ""


async def run_join(client: TelegramClient, task: dict) -> tuple[bool, dict, str]:
    try:
        entity = await _entity(client, task)
        await client(functions.channels.JoinChannelRequest(entity))
    except errors.InviteRequestSentError:
        return False, {}, "request_sent"
    except errors.UserBannedInChannelError:
        return False, {}, "banned"
    except errors.ChannelPrivateError:
        return False, {}, "private"
    except errors.UsersTooMuchError:
        return False, {}, "full"
    except (errors.FloodWaitError, errors.PeerFloodError) as exc:
        return False, {}, _flood(exc)
    except errors.RPCError as exc:
        return False, {}, (exc.message or type(exc).__name__)[:60]
    return True, {}, ""


async def run_scan(client: TelegramClient, task: dict, me_id: int) -> tuple[bool, dict, str]:
    """The latest messages of a group we are in: the backend picks a real question from them."""
    try:
        entity = await _entity(client, task)
        now = datetime.now(timezone.utc)
        messages = []
        async for message in client.iter_messages(entity, limit=60):
            if not message.raw_text:
                continue
            age = (now - message.date).total_seconds() / 3600 if message.date else 999
            messages.append({"id": message.id, "user_id": message.sender_id, "text": message.raw_text[:700], "age_hours": round(age, 1), "ours": message.sender_id == me_id})
        mentions = await _mentions(client, entity, me_id)
    except (errors.UserNotParticipantError, errors.ChannelPrivateError):
        return False, {}, "not_member"
    except errors.UserBannedInChannelError:
        return False, {}, "banned"
    except errors.FloodWaitError as exc:
        return False, {}, _flood(exc)
    return True, {"messages": messages, "mentions": mentions}, ""


async def _mentions(client: TelegramClient, entity, me_id: int) -> list[dict]:
    """Messages that mention or reply to this account in one group: people who talk to us get an answer."""
    try:
        got = await client(functions.messages.GetUnreadMentionsRequest(peer=entity, offset_id=0, add_offset=0, limit=10, max_id=0, min_id=0))
    except errors.RPCError:
        return []
    out = []
    for message in getattr(got, "messages", []) or []:
        if message.raw_text and message.sender_id and message.sender_id != me_id:
            out.append({"id": message.id, "user_id": message.sender_id, "text": message.raw_text[:700]})
    return out


async def run_send(client: TelegramClient, task: dict) -> tuple[bool, dict, str]:
    """One reply or one post. A refusal is reported by name and never tried again from here."""
    try:
        entity = await _entity(client, task)
        sent = await client.send_message(entity, task["text"], reply_to=task.get("reply_to_id") or None, link_preview=False)
    except errors.SlowModeWaitError as exc:
        return False, {}, f"slow_mode:{exc.seconds}"
    except (errors.ChatWriteForbiddenError, errors.ChatAdminRequiredError, errors.UserNotParticipantError):
        return False, {}, "cannot_write"
    except errors.UserBannedInChannelError:
        return False, {}, "banned"
    except (errors.ChatRestrictedError, errors.UserRestrictedError):
        return False, {}, "muted"
    except (errors.FloodWaitError, errors.PeerFloodError) as exc:
        return False, {}, _flood(exc)
    except errors.RPCError as exc:
        return False, {}, (exc.message or type(exc).__name__)[:60]
    return True, {"message_id": sent.id}, ""


async def run_check(client: TelegramClient, task: dict) -> tuple[bool, dict, str]:
    """Is our post still there? A missing or empty message means it was deleted."""
    message_id = task.get("parent_message_id")
    if not message_id:
        return False, {}, "no_message"
    try:
        entity = await _entity(client, task)
        message = await client.get_messages(entity, ids=message_id)
    except errors.UserBannedInChannelError:
        return False, {}, "banned"
    except (errors.UserNotParticipantError, errors.ChannelPrivateError):
        return False, {}, "not_member"
    except errors.FloodWaitError as exc:
        return False, {}, _flood(exc)
    except errors.RPCError as exc:
        return False, {}, (exc.message or type(exc).__name__)[:60]
    alive = message is not None and not isinstance(message, types.MessageEmpty)
    replies = []
    if alive:
        try:
            async for item in client.iter_messages(entity, reply_to=message_id, limit=20):
                if item.raw_text and item.sender_id:
                    replies.append({"id": item.id, "user_id": item.sender_id, "text": item.raw_text[:700]})
        except errors.RPCError:
            pass
    return True, {"alive": alive, "replies": replies}, ""


async def _admin(client: TelegramClient, task: dict):
    group = task.get("group") or {}
    if group.get("admin_username"):
        return await client.get_entity(group["admin_username"])
    return await client.get_entity(group["admin_user_id"])


async def run_ask_admin(client: TelegramClient, task: dict) -> tuple[bool, dict, str]:
    """The one open message to a group's admin, as Chamedoon (the brief's only exception to "no DMs to members")."""
    try:
        admin = await _admin(client, task)
        await client.send_message(admin, task["text"], link_preview=False)
    except (errors.UserPrivacyRestrictedError, errors.InputUserDeactivatedError, errors.UserIsBlockedError, errors.PeerIdInvalidError, ValueError, KeyError):
        return False, {}, "privacy"
    except (errors.FloodWaitError, errors.PeerFloodError) as exc:
        return False, {}, _flood(exc)
    except errors.RPCError as exc:
        return False, {}, (exc.message or type(exc).__name__)[:60]
    return True, {}, ""


async def run_admin_check(client: TelegramClient, task: dict) -> tuple[bool, dict, str]:
    """What the admin wrote back after our message, or nothing yet."""
    try:
        admin = await _admin(client, task)
        recent = await client.get_messages(admin, limit=10)
    except (errors.RPCError, ValueError, KeyError) as exc:
        return False, {}, (getattr(exc, "message", "") or type(exc).__name__)[:60]
    answer = []
    for message in recent:  # newest first: take what came in after our last message
        if message.out:
            break
        if message.raw_text:
            answer.append(message.raw_text)
    return True, {"answer": "\n".join(reversed(answer))[:1500]}, ""


async def run_leave(client: TelegramClient, task: dict) -> tuple[bool, dict, str]:
    """Leave a dead or dropped group, to stay under Telegram's 500-chat ceiling."""
    try:
        entity = await _entity(client, task)
        await client(functions.channels.LeaveChannelRequest(entity))
    except (errors.UserNotParticipantError, errors.ChannelPrivateError):
        return True, {}, ""
    except errors.FloodWaitError as exc:
        return False, {}, _flood(exc)
    except errors.RPCError as exc:
        return False, {}, (exc.message or type(exc).__name__)[:60]
    return True, {}, ""


async def run_recommend(client: TelegramClient, task: dict) -> tuple[bool, dict, str]:
    """Telegram's own channel recommendations for our channels and found channels; their linked discussion groups are the finds."""
    try:
        seeds = json.loads(task.get("text") or "[]")
    except ValueError:
        seeds = []
    found: dict[str, dict] = {}
    for seed in seeds[:20]:
        try:
            entity = await client.get_entity(seed.get("username"))
            got = await client(functions.channels.GetChannelRecommendationsRequest(channel=entity))
        except errors.FloodWaitError as exc:
            return bool(found), {"found": list(found.values())}, _flood(exc) if not found else ""
        except (errors.RPCError, ValueError):
            continue
        for chat in getattr(got, "chats", []) or []:
            if not isinstance(chat, types.Channel):
                continue
            discussion = None
            try:
                full = await client(functions.channels.GetFullChannelRequest(chat))
                linked = getattr(full.full_chat, "linked_chat_id", None)
                discussion = next((c for c in full.chats if c.id == linked), None) if linked else None
            except errors.RPCError:
                pass
            target = discussion if discussion is not None else chat
            if _public_group(target) and getattr(target, "megagroup", False) and target.username.lower() not in found:
                found[target.username.lower()] = {**_item(target, via=f"recommended with @{seed.get('username')}", city=seed.get("city") or ""), "found_by": "recommend"}
        await asyncio.sleep(random.uniform(3, 7))
    return True, {"found": list(found.values())}, ""


def _fetch(url: str) -> str:
    import urllib.request

    if not url.startswith("https://"):
        return ""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as reply:
            return reply.read(WEB_TEXT_MAX).decode("utf-8", "ignore")
    except Exception:
        return ""


async def run_research(client: TelegramClient, task: dict) -> tuple[bool, dict, str]:
    """Public pages (tgstat, telemetr): the worker fetches them, the backend extracts the @usernames. Nothing here logs in."""
    try:
        urls = json.loads(task.get("text") or "[]")
    except ValueError:
        urls = []
    pages = []
    for item in urls[:16]:
        text = await asyncio.to_thread(_fetch, str(item.get("url") or ""))
        if text:
            pages.append({"city": item.get("city") or "", "text": text})
        await asyncio.sleep(random.uniform(3, 8))
    return True, {"pages": pages}, ""


async def run_addlist(client: TelegramClient, task: dict) -> tuple[bool, dict, str]:
    """A shared folder link: read which public groups are in it (never joins the folder)."""
    slug = (task.get("text") or "").strip()
    try:
        got = await client(functions.chatlists.CheckChatlistInviteRequest(slug=slug))
    except errors.FloodWaitError as exc:
        return False, {}, _flood(exc)
    except errors.RPCError as exc:
        return False, {}, (exc.message or type(exc).__name__)[:60]
    found = [{**_item(chat, via="folder link", city=""), "found_by": "addlist"} for chat in getattr(got, "chats", []) or [] if _public_group(chat) and getattr(chat, "megagroup", False)]
    return True, {"found": found}, ""


async def run_react(client: TelegramClient, task: dict) -> tuple[bool, dict, str]:
    """A normal-looking visit between joins: read the group, mark it read, sometimes react to someone else's message."""
    try:
        plan = json.loads(task.get("text") or "{}")
    except ValueError:
        plan = {}
    try:
        entity = await _entity(client, task)
        messages = await client.get_messages(entity, limit=15)
        await asyncio.sleep(random.uniform(2, 8))
        await client.send_read_acknowledge(entity)
        others = [m for m in messages if not getattr(m, "out", False) and getattr(m, "raw_text", "")]
        if plan.get("react") and others:
            await asyncio.sleep(random.uniform(3, 12))
            target = random.choice(others[:8])
            try:
                await client(functions.messages.SendReactionRequest(peer=entity, msg_id=target.id, reaction=[types.ReactionEmoji(emoticon=str(plan.get("emoji") or "👍"))]))
            except errors.FloodWaitError:
                raise
            except errors.RPCError:
                logger.info("a reaction was refused in this group; the visit still counts")
    except errors.FloodWaitError as exc:
        return False, {}, _flood(exc)
    except (errors.RPCError, ValueError):
        return False, {}, "not_member"
    return True, {}, ""


async def run_task(client: TelegramClient, task: dict, me_id: int) -> tuple[bool, dict, str]:
    kind = task["kind"]
    if kind.startswith("scout_"):
        import scout  # source scout: the same worker loop, its own tasks

        return await scout.run_task(client, task)
    if kind == "search":
        return await run_search(client, task)
    if kind == "read":
        return await run_read(client, task)
    if kind == "join":
        return await run_join(client, task)
    if kind == "scan":
        return await run_scan(client, task, me_id)
    if kind in {"reply", "post"}:
        return await run_send(client, task)
    if kind == "check":
        return await run_check(client, task)
    if kind == "ask_admin":
        return await run_ask_admin(client, task)
    if kind == "admin_check":
        return await run_admin_check(client, task)
    runners = {"leave": run_leave, "recommend": run_recommend, "research": run_research, "addlist": run_addlist, "react": run_react}
    if kind in runners:
        return await runners[kind](client, task)
    return False, {}, "unknown_kind"


async def work(client: TelegramClient, name: str, me_id: int) -> None:
    """Up to a few tasks per poll, with a pause between them like a person would."""
    grouplisten.listen(client, name)
    for _ in range(TASKS_PER_POLL):
        task = (await asyncio.to_thread(api_client.group_next, name)).get("task")
        if not task:
            return
        try:
            ok, data, error = await run_task(client, task, me_id)
        except (errors.AuthKeyUnregisteredError, errors.SessionRevokedError, errors.UserDeactivatedError, errors.UserDeactivatedBanError):
            raise
        except Exception as exc:  # one broken task must not stop the account
            logger.exception("%s: group task %s (%s) crashed", name, task.get("id"), task.get("kind"))
            ok, data, error = False, {}, f"worker_error:{type(exc).__name__}"[:60]
        await asyncio.to_thread(api_client.group_result, task["id"], ok=ok, data=data, error=error)
        logger.info("%s: group task %s %s -> %s%s", name, task["id"], task["kind"], "ok" if ok else "failed", f" ({error})" if error else "")
        await asyncio.sleep(random.uniform(20, 60))
