from __future__ import annotations

import json
import urllib.error
import urllib.request

from config import API_BASE_URL, OUTREACH_SERVICE_SECRET


class OutreachApiError(Exception):
    pass


def claim(account: str) -> dict:
    # The claim reads posts with the model before a first message: it can take longer than a plain request.
    return _request("POST", "/api/outreach/claim/", {"account": account}, timeout=55)


def result(message_id: int, outcome: str, **fields) -> dict:
    return _request("POST", f"/api/outreach/{message_id}/result/", {"outcome": outcome, **fields})


def video_result(message_id: int, *, ok: bool, error: str = "", telegram_message_id: int | None = None) -> dict:
    return _request("POST", f"/api/outreach/{message_id}/video/", {"ok": ok, "error": error, "telegram_message_id": telegram_message_id})


def inbound(*, account: str, telegram_user_id: int, username: str, message_id: int, text: str, has_photo: bool, has_video: bool = False, sent_at: str = "", media: str = "") -> dict:
    return _request(
        "POST",
        "/api/outreach/inbound/",
        {
            "account": account,
            "telegram_user_id": telegram_user_id,
            "username": username,
            "message_id": message_id,
            "text": text,
            "has_photo": has_photo,
            "has_video": has_video,
            "media": media,
            "sent_at": sent_at,
        },
    )


def outbound(*, account: str, telegram_user_id: int, message_id: int, text: str, sent_at: str = "", via_bot: bool = False) -> dict:
    return _request(
        "POST",
        "/api/outreach/outbound/",
        {"account": account, "telegram_user_id": telegram_user_id, "message_id": message_id, "text": text, "sent_at": sent_at, "via_bot": via_bot},
    )


def chats(account: str) -> dict:
    return _request("GET", f"/api/outreach/chats/?account={account}")


def inbound_photo(turn_id: int, data_base64: str) -> dict:
    return _request("POST", f"/api/outreach/turn/{turn_id}/photo/", {"data": data_base64})


def agent_next(account: str) -> dict:
    return _request("POST", "/api/outreach/agent/next/", {"account": account}, timeout=55)


def agent_result(turn_id: int, *, ok: bool, telegram_message_id: int | None = None, error: str = "", retry_after_seconds: int | None = None) -> dict:
    return _request(
        "POST",
        f"/api/outreach/turn/{turn_id}/sent/",
        {"ok": ok, "telegram_message_id": telegram_message_id, "error": error, "retry_after_seconds": retry_after_seconds},
    )


def hold(message_id: int, reason: str = "") -> dict:
    return _request("POST", f"/api/outreach/{message_id}/hold/", {"reason": reason})


def release(message_id: int) -> dict:
    return _request("POST", f"/api/outreach/{message_id}/release/", {})


def build() -> dict:
    return _request("POST", "/api/outreach/build/", {})


def heartbeat(account: str = "", *, session_invalid: bool = False, error: str = "", spambot: str = "", telegram_user_id: int | None = None) -> dict:
    payload = {"account": account, "session_invalid": session_invalid, "error": error, "spambot": spambot}
    if telegram_user_id:
        payload["telegram_user_id"] = telegram_user_id  # the account's own id: the housing bot's inline allow-list
    return _request("POST", "/api/outreach/heartbeat/", payload)


def inline_next(account: str) -> dict:
    return _request("POST", "/api/outreach/inline/next/", {"account": account})


def inline_result(card_id: int, *, ok: bool, telegram_message_id: int | None = None, error: str = "") -> dict:
    return _request("POST", f"/api/outreach/inline/{card_id}/result/", {"ok": ok, "telegram_message_id": telegram_message_id, "error": error})


def groups() -> dict:
    return _request("GET", "/api/outreach/groups/")


def group_question(**fields) -> dict:
    return _request("POST", "/api/outreach/group-question/", fields)


def preview(limit: int = 5) -> dict:
    return _request("GET", f"/api/outreach/preview/?limit={int(limit)}")


def _request(method: str, path: str, payload: dict | None = None, *, timeout: int = 20) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        f"{API_BASE_URL}{path}",
        data=data,
        method=method,
        headers={
            "Content-Type": "application/json",
            "X-Outreach-Secret": OUTREACH_SERVICE_SECRET,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
        return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8")
        raise OutreachApiError(detail or f"Backend {exc.code} for {path}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        raise OutreachApiError(f"Backend unavailable for {path}: {exc}") from exc


def group_next(account: str) -> dict:
    """Next task of the group agent for this account (the backend plans and checks every limit)."""
    return _request("POST", "/api/outreach/group/next/", {"account": account})


def group_result(task_id: int, *, ok: bool, data: dict | None = None, error: str = "") -> dict:
    return _request("POST", f"/api/outreach/group/{task_id}/result/", {"ok": ok, "data": data or {}, "error": error})


def adgroup_next(account: str) -> dict:
    """Next task of the ad-groups lane: forward one of our channel posts into a group, or look at an earlier forward."""
    return _request("POST", "/api/outreach/adgroup/next/", {"account": account})


def adgroup_forward_result(task_id: int, *, ok: bool, message_id: int | None = None, error: str = "", views_before: int | None = None) -> dict:
    body = {"ok": ok, "message_id": message_id, "error": error}
    if views_before is not None:
        body["views_before"] = views_before  # the post's own counter right before the forward
    return _request("POST", f"/api/outreach/adgroup/{task_id}/forward/", body)


def adgroup_join_result(task_id: int, result: str) -> dict:
    return _request("POST", f"/api/outreach/adgroup/{task_id}/join/", {"result": result})


def adgroup_check_result(task_id: int, *, when: str, alive: bool, views: int | None = None, reactions: int | None = None, replies: int | None = None, error: str = "") -> dict:
    return _request("POST", f"/api/outreach/adgroup/{task_id}/check/", {"when": when, "alive": alive, "views": views, "reactions": reactions, "replies": replies, "error": error})


def yield_next(account: str) -> dict:
    """Next reading of a forwarded post's view counter (1 h, 6 h, 24 h, 72 h after the forward)."""
    return _request("POST", "/api/outreach/yield/next/", {"account": account})


def yield_result(task_id: int, *, stage: str, views: int | None = None, forwards: int | None = None, error: str = "") -> dict:
    return _request("POST", f"/api/outreach/yield/{task_id}/views/", {"stage": stage, "views": views, "forwards": forwards, "error": error})


def folders_plan(account: str) -> dict:
    """The city and country chat folders this account should have."""
    return _request("POST", "/api/outreach/folders/plan/", {"account": account})
