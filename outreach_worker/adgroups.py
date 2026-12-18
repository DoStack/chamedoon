"""Telegram side of the ad-groups lane: one real forward of one of our channel posts into a group, and a look at forwards
sent earlier. The backend plans every forward and decides every stop; this only does the task and reports a word.

Only the forward itself goes into the group: no text, no link, nothing else (rule of 2026-12-01). Nothing here works around
a ban, a limit or a deletion, and a task is never retried here.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re

from telethon import TelegramClient, errors

import api_client
import yieldwork

logger = logging.getLogger("chamedoon.outreach.adgroups")

ACCOUNT = "monis"
ACCOUNTS = ("monis", "sara", "saeid", "fateme", "niloofar")  # the backend decides who gets which task (forward, check, join)
ADGROUP_POLL_SECONDS = 120


def _flood(exc: Exception) -> str:
    seconds = getattr(exc, "seconds", 0) or 0
    return f"flood:{type(exc).__name__}:{seconds}"[:60]


def _err(name: str):
    return getattr(errors, name, ())


def error_word(exc: Exception) -> str:
    """One word the backend knows (adminyar.adgroups.results). Unknown errors are not a stop: failed for the day only."""
    text = str(getattr(exc, "message", "") or exc).upper()
    if isinstance(exc, errors.PeerFloodError):
        return "peer_flood"
    if isinstance(exc, errors.FloodWaitError):
        return _flood(exc)
    if isinstance(exc, errors.SlowModeWaitError):
        return f"slow_mode:{getattr(exc, 'seconds', 0) or 0}"
    if isinstance(exc, (errors.AuthKeyUnregisteredError, errors.SessionRevokedError, errors.UserDeactivatedError, errors.UserDeactivatedBanError)):
        return "session_invalid"
    if "FORWARDS_RESTRICTED" in text or "CHAT_FORWARDS" in text:
        return "protected_source"
    forbidden = re.fullmatch(r"ChatSend(\w+?)ForbiddenError", type(exc).__name__)
    if forbidden:  # the group refuses this kind of media (videos, photos, plain text, links...): the backend retries with another post
        return f"media_forbidden:{forbidden.group(1).lower()}"[:60]
    if isinstance(exc, errors.UserBannedInChannelError):
        return "banned"
    if isinstance(exc, (errors.ChatWriteForbiddenError, errors.ChatAdminRequiredError)):
        return "cannot_write"
    if isinstance(exc, (errors.ChatRestrictedError, errors.UserRestrictedError)):
        return "muted"
    if isinstance(exc, (errors.UserNotParticipantError, errors.ChannelPrivateError)):
        return "not_member"
    if isinstance(exc, (errors.UsernameNotOccupiedError, errors.UsernameInvalidError)):
        return "not_found"
    if isinstance(exc, (errors.MessageIdInvalidError,)):
        return "source_gone"
    return f"worker_error:{type(exc).__name__}"[:60]


async def _entity(client: TelegramClient, key):
    return await client.get_entity(key)


async def run_forward(client: TelegramClient, task: dict) -> tuple[bool, int | None, str]:
    """Forward the post (an album is several ids) from our channel into the group. Returns (ok, first message id in the group, error)."""
    group, channel = task.get("group") or {}, task.get("channel") or {}
    ids = [int(i) for i in task.get("message_ids") or []]
    if not ids:
        return False, None, "source_gone"
    try:
        target = await _entity(client, group.get("username") or group.get("tg_id"))
        source = await _entity(client, channel.get("username") or channel.get("tg_id"))
        sent = await client.forward_messages(target, ids, from_peer=source)
    except (errors.RPCError, ValueError) as exc:
        return False, None, error_word(exc) if not isinstance(exc, ValueError) else "not_found"
    messages = sent if isinstance(sent, list) else [sent]
    messages = [m for m in messages if m is not None]
    if not messages:
        return False, None, "worker_error:empty_forward"
    return True, min(m.id for m in messages), ""


async def run_check(client: TelegramClient, task: dict) -> dict:
    """Is the forwarded copy still in the group, and what does it show (views are the channel post's own counter)."""
    group = task.get("group") or {}
    try:
        target = await _entity(client, group.get("username") or group.get("tg_id"))
        found = await client.get_messages(target, ids=[int(task["group_message_id"])])
    except (errors.RPCError, ValueError) as exc:
        return {"error": error_word(exc) if not isinstance(exc, ValueError) else "not_found"}
    message = found[0] if found else None
    if message is None or type(message).__name__ == "MessageEmpty":
        return {"alive": False}
    reactions = getattr(message, "reactions", None)
    count = sum(getattr(r, "count", 0) or 0 for r in (getattr(reactions, "results", None) or [])) if reactions is not None else None
    replies = getattr(getattr(message, "replies", None), "replies", None)
    return {"alive": True, "views": message.views, "reactions": count, "replies": replies}


async def run_join(client: TelegramClient, task: dict) -> str:
    """Join one public ad group with this account. Looks first: a group that forbids posting is never joined. Returns the word the backend
    knows: joined, banned, private, request_sent, full, no_write, flood:<name>:<seconds>, or an error word."""
    from telethon import functions

    group = task.get("group") or {}
    try:
        entity = await _entity(client, group.get("username") or group.get("tg_id"))
        rights = getattr(entity, "default_banned_rights", None)
        if rights is not None and getattr(rights, "send_messages", False):
            return "no_write"
        if getattr(entity, "broadcast", False) and not getattr(entity, "megagroup", False):
            return "no_write"  # a channel, not a group: nobody can post there
        await client(functions.channels.JoinChannelRequest(entity))
        return "joined"
    except errors.InviteRequestSentError:
        return "request_sent"
    except errors.UserBannedInChannelError:
        return "banned"
    except errors.ChannelPrivateError:
        return "private"
    except errors.UsersTooMuchError:
        return "full"
    except errors.FloodWaitError as exc:
        return _flood(exc)
    except (errors.UsernameNotOccupiedError, errors.UsernameInvalidError):
        return "private"
    except (errors.RPCError, ValueError) as exc:
        word = error_word(exc)
        return word if word.startswith("flood") else f"error:{type(exc).__name__}"[:60]


async def work(client: TelegramClient, name: str) -> None:
    """One task per poll, with a person-like pause. Auth errors go up: the worker's own session handling takes over."""
    task = (await asyncio.to_thread(api_client.adgroup_next, name)).get("task")
    if not task:
        return
    if task.get("type") == "forward":
        views_before = await yieldwork.read_views(client, task.get("channel") or {}, (task.get("message_ids") or [None])[0])  # never blocks the forward
        try:
            ok, message_id, error = await run_forward(client, task)
        except (errors.AuthKeyUnregisteredError, errors.SessionRevokedError, errors.UserDeactivatedError, errors.UserDeactivatedBanError):
            await asyncio.to_thread(api_client.adgroup_forward_result, task["id"], ok=False, error="session_invalid")
            raise
        except Exception as exc:  # one broken task must not stop the account
            logger.exception("%s: ad forward %s crashed", name, task.get("id"))
            ok, message_id, error = False, None, f"worker_error:{type(exc).__name__}"[:60]
        await asyncio.to_thread(api_client.adgroup_forward_result, task["id"], ok=ok, message_id=message_id, error=error, views_before=views_before)
        logger.info("%s: ad forward %s -> %s%s", name, task["id"], "ok" if ok else "failed", f" ({error})" if error else "")
    elif task.get("type") == "check":
        try:
            found = await run_check(client, task)
        except Exception as exc:  # noqa: BLE001
            found = {"error": f"worker_error:{type(exc).__name__}"[:60]}
        await asyncio.to_thread(api_client.adgroup_check_result, task["id"], when=task["when"], alive=bool(found.get("alive")), views=found.get("views"),
                                reactions=found.get("reactions"), replies=found.get("replies"), error=found.get("error", ""))
        logger.info("%s: ad check %s %s -> %s", name, task["id"], task["when"], found)
    elif task.get("type") == "join":
        try:
            result = await run_join(client, task)
        except (errors.AuthKeyUnregisteredError, errors.SessionRevokedError, errors.UserDeactivatedError, errors.UserDeactivatedBanError):
            await asyncio.to_thread(api_client.adgroup_join_result, task["id"], "error:session_invalid")
            raise
        except Exception as exc:  # noqa: BLE001
            result = f"error:{type(exc).__name__}"[:60]
        await asyncio.to_thread(api_client.adgroup_join_result, task["id"], result)
        logger.info("%s: ad join %s -> %s", name, task["id"], result)
    await asyncio.sleep(random.uniform(5, 20))
