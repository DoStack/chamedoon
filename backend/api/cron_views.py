from __future__ import annotations

import logging
from functools import wraps

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from rest_framework import status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.request import Request
from rest_framework.response import Response

from api.permissions import IsCronService
from item_requests.services import expire_due_requests
from support.services import auto_close_stale_tickets
from home.job import home_enabled, run_home_job
from market.extract import convert_stored_posts, extract_channels_only, publish_stored_requests
from market.ingest import clamp_lookback_days, ingest_all_market_channels, market_ingest_enabled
from market.job import DAILY_LOOKBACK_DAYS
from market.migrate import migrate_market_posts
from outreach.sender import send_next, sender_configured
from outreach.services import build_outreach_queue, building_enabled

from api.config_check import OUTREACH_SENDER_NAMES, missing_message, report_missing, telegram_reader_missing

logger = logging.getLogger("chamedoon.config")


def cron_endpoint(func):
    """A Vercel cron view. Without CRON_SECRET, Vercel sends no credentials and every run used to
    fail with a bare 403 nobody looked at: answer 503 naming the missing setting, log it at ERROR,
    and never run the job."""
    drf_view = api_view(["GET", "POST"])(authentication_classes([])(permission_classes([IsCronService])(func)))

    @wraps(func)
    def view(request, *args, **kwargs):
        if not (getattr(settings, "CRON_SECRET", "") or "").strip():
            message = missing_message(["CRON_SECRET"])
            logger.error("Cron %s refused: %s", request.path, message)
            return JsonResponse({"ok": False, "error": message}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return drf_view(request, *args, **kwargs)

    return csrf_exempt(view)


def _reader_warning(where: str) -> dict:
    """Market reads fall back to public previews without the Telegram session: say so, loudly."""
    names = telegram_reader_missing()
    return {"degraded": report_missing(f"{where} telegram reader", names)} if names else {}


def _lookback_days(request: Request):
    raw = request.query_params.get("days") or request.data.get("days")
    if raw in {None, ""}:
        return DAILY_LOOKBACK_DAYS
    return clamp_lookback_days(raw)


def _cron_run_payload(run: dict, step: str, *, closed_tickets: int = 0) -> dict:
    return {
        "ok": bool(run.get("ok")),
        "step": step,
        "days": run.get("days"),
        "expired": run.get("expired", 0),
        "closed_tickets": closed_tickets,
        "ingest": run.get("ingest"),
        "migrate": run.get("migrate"),
        "publish": run.get("publish"),
        "result": run.get("result"),
    }


@cron_endpoint
def ingest_market_channel_cron(_request: Request) -> Response:
    if not market_ingest_enabled():
        return Response({"ok": False, "error": "market ingest disabled"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    result = {**ingest_all_market_channels(), **_reader_warning("market-channel")}
    code = status.HTTP_200_OK if result.get("ok") else status.HTTP_502_BAD_GATEWAY
    return Response(result, status=code)


@cron_endpoint
def migrate_market_posts_cron(request: Request) -> Response:
    return market_extract_cron(getattr(request, "_request", request))


@cron_endpoint
def market_extract_cron(request: Request) -> Response:
    closed_tickets = auto_close_stale_tickets()
    if not market_ingest_enabled():
        expired = expire_due_requests()
        return Response(
            {
                "ok": False,
                "step": "extract",
                "error": "market ingest disabled",
                "expired": expired,
                "closed_tickets": closed_tickets,
            },
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    run = extract_channels_only(days=_lookback_days(request))
    payload = {**_cron_run_payload(run, "extract", closed_tickets=closed_tickets), **_reader_warning("market-extract")}
    return Response(payload, status=status.HTTP_200_OK)


@cron_endpoint
def market_convert_cron(request: Request) -> Response:
    if not market_ingest_enabled():
        return Response(
            {"ok": False, "step": "convert", "error": "market ingest disabled"},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    run = convert_stored_posts(days=_lookback_days(request))
    from activity import crawl as crawl_log

    crawl_log.convert_run(run)
    return Response(_cron_run_payload(run, "convert"), status=status.HTTP_200_OK)


@cron_endpoint
def market_publish_cron(_request: Request) -> Response:
    run = publish_stored_requests()
    return Response(_cron_run_payload(run, "publish"), status=status.HTTP_200_OK)


@cron_endpoint
def expire_requests_cron(_request: Request) -> Response:
    expired = expire_due_requests()
    return Response({"ok": True, "expired": expired}, status=status.HTTP_200_OK)


@cron_endpoint
def auto_close_tickets_cron(_request: Request) -> Response:
    closed = auto_close_stale_tickets()
    return Response({"ok": True, "closed": closed}, status=status.HTTP_200_OK)


@cron_endpoint
def outreach_build_cron(_request: Request) -> Response:
    if not building_enabled():
        return Response(
            {"ok": False, "step": "outreach-build", "error": "outreach disabled"},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    result = build_outreach_queue()
    return Response({"ok": True, "step": "outreach-build", **result.as_dict()}, status=status.HTTP_200_OK)


@cron_endpoint
def outreach_send_cron(_request: Request) -> Response:
    """Send at most one queued DM; each daily schedule of this cron is one send slot."""
    if not sender_configured():
        names = [name for name in OUTREACH_SENDER_NAMES if not getattr(settings, name, "")]
        message = report_missing("outreach-send", names or OUTREACH_SENDER_NAMES)
        return Response(
            {"ok": False, "step": "outreach-send", "error": message, "skipped": message},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    return Response({"ok": True, "step": "outreach-send", **send_next()}, status=status.HTTP_200_OK)


@cron_endpoint
def retry_market_llm_cron(_request: Request) -> Response:
    if not market_ingest_enabled():
        return Response({"ok": False, "error": "market ingest disabled"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    migrated = migrate_market_posts(pending_llm_only=True)
    return Response({"ok": True, "migrate": migrated}, status=status.HTTP_200_OK)


@cron_endpoint
def home_job_cron(request: Request) -> Response:
    """Housing: read sources, AI-review a batch, then photos. ?step=ingest|review|media|vision|publish|alerts|freshness|all, ?limit=, ?days=."""
    from home.botlog import purge_daily

    # Before the switch: retention does not stop because Home is off.
    purge_daily()
    if not home_enabled():
        return Response({"ok": False, "error": "home disabled"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    params = {**request.query_params.dict(), **(request.data if hasattr(request.data, "get") else {})}
    step = str(params.get("step") or "all")
    if step not in {"all", "ingest", "review", "media", "vision", "publish", "alerts", "freshness", "snapshots"}:
        step = "all"
    try:
        limit = max(1, min(100, int(params.get("limit")))) if params.get("limit") else None
    except (TypeError, ValueError):
        limit = None
    result = run_home_job(
        step=step,
        days=clamp_lookback_days(params.get("days")) if params.get("days") else None,
        review_limit=limit,
        media_limit=min(limit, 60) if limit else None,
    )
    # Courier channel glass buttons reuse this frequent cron so broken startapp
    # links on already-sent posts get rewritten without waiting for market-publish.
    try:
        from notifications.channel import refresh_recent_channel_buttons

        result["courier_buttons_refreshed"] = refresh_recent_channel_buttons(limit=40)
    except Exception:
        result["courier_buttons_refreshed"] = 0
    # Same for the per-country courier channels: a few requests per run, so they go out
    # within hours instead of waiting for the daily market-publish.
    try:
        import time

        from notifications.country_channels import publish_country_channels

        result["courier_country_channels"] = publish_country_channels(stop_at=time.monotonic() + 20)
    except Exception:
        result["courier_country_channels"] = {"ok": False}
    return Response(result, status=status.HTTP_200_OK if result.get("ok") else status.HTTP_502_BAD_GATEWAY)
