"""Views of the forwarded channel posts and the city chat folders. Read only towards Telegram, apart from the folders of the account itself.

- read_views: the post's own view counter (the copy in a group shows it): just before a forward, then 1, 6, 24 and 72 h later.
- sync_folders: "CHM <city>" folders on the account, built from chats it is already in (never joins, never leaves, never touches other folders).
Sessions stay where they are: this uses the client the worker already holds.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import random
import time

from telethon import TelegramClient, errors, functions, types, utils

import api_client

logger = logging.getLogger("chamedoon.outreach.yield")

YIELD_POLL_SECONDS = 150
FOLDER_EVERY_SECONDS = 6 * 3600
FOLDER_PREFIX = "CHM "
FOLDER_PEER_LIMIT = 100
COUNTRY_NAMES = {"Canada", "Germany"}  # same as adminyar/adgroups/folders.py COUNTRY
_last_folders: dict[str, float] = {}


async def read_views(client: TelegramClient, channel: dict, message_id) -> int | None:
    """The view counter of one channel post, or None (never raises: a missing reading must not stop a forward)."""
    try:
        if not message_id:
            return None
        entity = await client.get_entity(channel.get("username") or channel.get("tg_id"))
        found = await client.get_messages(entity, ids=[int(message_id)])
        message = found[0] if found else None
        if message is None or type(message).__name__ == "MessageEmpty":
            return None
        return message.views
    except Exception as exc:  # noqa: BLE001
        logger.info("views not read: %s", type(exc).__name__)
        return None


async def work_views(client: TelegramClient, name: str) -> None:
    for _ in range(3):  # a few readings per poll, with a pause between
        task = (await asyncio.to_thread(api_client.yield_next, name)).get("task")
        if not task:
            return
        views = await read_views(client, task.get("channel") or {}, task.get("message_id"))
        await asyncio.to_thread(api_client.yield_result, task["id"], stage=task["stage"], views=views, error="" if views is not None else "unreadable")
        logger.info("%s: views %s %s -> %s", name, task["id"], task["stage"], views)
        await asyncio.sleep(random.uniform(3, 8))


# ---- folders ----------------------------------------------------------------
def _title_text(title) -> str:
    return getattr(title, "text", title) or ""


def _make_title(text: str):
    """Newer layers want TextWithEntities for a folder title, older ones a plain string."""
    cls = getattr(types, "TextWithEntities", None)
    if cls is not None and "TextWithEntities" in str(inspect.signature(types.DialogFilter.__init__)):
        return cls(text=text, entities=[])
    return text


async def _dialog_index(client: TelegramClient) -> dict:
    """Chats this account is in: lower username -> input peer, and peer id -> input peer."""
    by_name, by_id = {}, {}
    async for dialog in client.iter_dialogs():
        entity = dialog.entity
        peer = utils.get_input_peer(entity)
        by_id[utils.get_peer_id(entity)] = peer
        username = getattr(entity, "username", None)
        if username:
            by_name[username.lower()] = peer
    return {"name": by_name, "id": by_id}


def _wanted(folder: dict, index: dict) -> list:
    peers, seen = [], set()
    for want in folder.get("peers") or []:
        peer = index["name"].get((want.get("username") or "").lower())
        if peer is None and want.get("tg_id"):
            tg_id = int(want["tg_id"])
            peer = index["id"].get(tg_id) or index["id"].get(-1000000000000 - tg_id if tg_id > 0 else tg_id)
        if peer is not None:
            key = utils.get_peer_id(peer)
            if key not in seen:
                seen.add(key)
                peers.append(peer)
    return peers[:FOLDER_PEER_LIMIT]


async def sync_folders(client: TelegramClient, name: str) -> dict:
    """Make the "CHM ..." folders match the plan. Returns {title: (in folder, planned)}. Safe to repeat."""
    plan = (await asyncio.to_thread(api_client.folders_plan, name)).get("folders") or []
    if not plan:
        return {}
    index = await _dialog_index(client)
    got = await client(functions.messages.GetDialogFiltersRequest())
    filters = getattr(got, "filters", got) or []
    mine = {_title_text(f.title): f for f in filters if hasattr(f, "include_peers") and _title_text(f.title).startswith(FOLDER_PREFIX)}
    used_ids = {f.id for f in filters if hasattr(f, "id")}
    out = {}
    countries = {FOLDER_PREFIX + n for n in COUNTRY_NAMES}
    for folder in plan:
        title = folder["title"]
        peers = _wanted(folder, index)
        out[title] = (len(peers), len(folder.get("peers") or []))
        if not peers:
            continue
        existing = mine.get(title)
        if existing is not None:
            if {utils.get_peer_id(p) for p in existing.include_peers} == {utils.get_peer_id(p) for p in peers}:
                continue
            new = types.DialogFilter(id=existing.id, title=existing.title, include_peers=peers, exclude_peers=existing.exclude_peers or [],
                                     pinned_peers=existing.pinned_peers or [], emoticon=getattr(existing, "emoticon", None))
        else:
            fid = next(i for i in range(2, 256) if i not in used_ids)
            used_ids.add(fid)
            new = types.DialogFilter(id=fid, title=_make_title(title), include_peers=peers, exclude_peers=[], pinned_peers=[])
        for attempt in (1, 2):
            try:
                await client(functions.messages.UpdateDialogFilterRequest(id=new.id, filter=new))
                logger.info("%s: folder %s -> %d chats", name, title, len(peers))
                mine[title] = new
                break
            except errors.RPCError as exc:
                reason = getattr(exc, "message", "") or type(exc).__name__
                logger.warning("%s: folder %s not saved (%s), %d folders on the account", name, title, reason, len(filters))
                if not ("TOO_MUCH" in reason or "LIMIT" in reason):
                    break
                # At the cap: free one slot by deleting one of OUR OWN country folders (never a foreign one), then retry once.
                victim = next((t for t in mine if t in countries and t != title and title not in countries), None) if attempt == 1 else None
                if victim is None:
                    return out
                try:
                    await client(functions.messages.UpdateDialogFilterRequest(id=mine[victim].id))
                    logger.info("%s: folder %s removed to make room for %s", name, victim, title)
                    used_ids.discard(mine.pop(victim).id)
                    await asyncio.sleep(random.uniform(2, 4))
                except errors.RPCError:
                    return out
        await asyncio.sleep(random.uniform(2, 5))
    return out


async def work(client: TelegramClient, name: str) -> None:
    """Never raises towards the worker loop except session loss, which its own handling deals with."""
    try:
        await work_views(client, name)
        if time.monotonic() - _last_folders.get(name, -FOLDER_EVERY_SECONDS) >= FOLDER_EVERY_SECONDS:
            _last_folders[name] = time.monotonic()
            await sync_folders(client, name)
    except (errors.AuthKeyUnregisteredError, errors.SessionRevokedError, errors.UserDeactivatedError, errors.UserDeactivatedBanError):
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("%s: yield work failed (%s)", name, type(exc).__name__)
