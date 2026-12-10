"""HogQL reads from PostHog, cached for five minutes. A failed call returns None and the page says the number is missing."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import urllib.request
from datetime import timezone

from django.core.cache import cache

logger = logging.getLogger(__name__)
TTL = 300
TIMEOUT = 20


def project_id() -> str:
    return os.environ.get("POSTHOG_PROJECT_ID", "709366")


def app_origin() -> str:
    return os.environ.get("POSTHOG_APP_ORIGIN", "https://us.posthog.com").rstrip("/")


def person_url(telegram_id: int) -> str:
    return f"{app_origin()}/project/{project_id()}/person/tg_{telegram_id}"


def replay_url(session_id: str) -> str:
    return f"{app_origin()}/project/{project_id()}/replay/{session_id}"


def project_url(path: str = "") -> str:
    return f"{app_origin()}/project/{project_id()}/{path.lstrip('/')}"


def hogql(query: str, ttl: int = TTL) -> list[list] | None:
    key = os.environ.get("POSTHOG_PERSONAL_KEY", "")
    if not key:
        return None
    cache_key = "ph:" + hashlib.sha1(query.encode()).hexdigest()
    found = cache.get(cache_key)
    if found is not None:
        return found
    host = os.environ.get("POSTHOG_API_HOST", app_origin()).rstrip("/")
    body = json.dumps({"query": {"kind": "HogQLQuery", "query": query}, "name": "pulse"}).encode()
    request = urllib.request.Request(
        f"{host}/api/projects/{project_id()}/query/",
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            result = json.load(response).get("results") or []
    except Exception:
        logger.warning("pulse_posthog_failed", exc_info=True)
        return None
    cache.set(cache_key, result, ttl)
    return result


# Events a person makes on purpose. Job events and passive ones (vitals, lifecycle) are left out.
HOUSING_ACTIVE = ("app_opened", "bot_message", "bot_command", "bot_button", "bot_chat", "feed_view", "listing_open", "contact_revealed", "deeplink_open")
# Courier (باربری) Mini App and bot: opening a request, a route search, posting, the contact, matches (2026-12-10).
COURIER_ACTIVE = (
    "courier_boot", "courier_deeplink", "courier_request_open", "courier_route_list_view", "courier_post_start", "courier_post_submit",
    "courier_post_submitted", "courier_contact_shown", "courier_contact_copy", "courier_contact_telegram_tap", "courier_contact_revealed",
    "courier_mine_view", "courier_inbox_view", "courier_match_open", "courier_match_rating_sent", "courier_alert_create",
)
ACTIVE_EVENTS = HOUSING_ACTIVE + COURIER_ACTIVE
NOISE_EVENTS = ("$web_vitals", "$autocapture", "header_collapse", "visibility_changed", "$pageleave", "$set", "tg_lifecycle", "api_request", "review_cycle", "ingest_cycle", "publish_cycle")


def _in(names) -> str:
    return "(" + ",".join("'" + n.replace("'", "") + "'" for n in names) + ")"


def _when(span) -> str:
    """A HogQL time filter: a number of days back from now, or a (start, end) pair of aware datetimes (end exclusive)."""
    if isinstance(span, (tuple, list)):
        start, end = (d.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") for d in span)
        return f"timestamp >= toDateTime('{start}', 'UTC') and timestamp < toDateTime('{end}', 'UTC')"
    return f"timestamp > now() - interval {int(span)} day"


def team_filter(team_ids: list[int]) -> str:
    # Shadow users (telegram id >= 9e12, 13 digits) never reach PostHog as people, but if one does it never counts.
    shadow = " and not (startsWith(distinct_id, 'tg_9') and length(distinct_id) >= 16)"
    if not team_ids:
        return shadow
    return shadow + " and distinct_id not in " + _in([f"tg_{t}" for t in team_ids])


def active_per_day(days, team_ids: list[int]) -> dict[str, int] | None:
    res = hogql(
        f"select toString(toDate(timestamp)) d, count(distinct person_id) from events where {_when(days)} "
        f"and event in {_in(ACTIVE_EVENTS)}{team_filter(team_ids)} group by d order by d"
    )
    return None if res is None else {r[0]: r[1] for r in res}


def active_counts(team_ids: list[int]) -> dict | None:
    res = hogql(
        "select count(distinct if(timestamp > now() - interval 1 day, person_id, null)), count(distinct if(timestamp > now() - interval 7 day, person_id, null)), "
        f"count(distinct person_id) from events where timestamp > now() - interval 30 day and event in {_in(ACTIVE_EVENTS)}{team_filter(team_ids)}"
    )
    if not res:
        return None
    d1, d7, d30 = res[0]
    return {"d1": d1, "d7": d7, "d30": d30}


def funnel(steps: list[str], days, team_ids: list[int]) -> list[int] | None:
    conds = ", ".join(f"event='{s}'" for s in steps)
    res = hogql(
        f"select level, count() from (select person_id, windowFunnel(86400)(toDateTime(timestamp), {conds}) as level from events "
        f"where {_when(days)}{team_filter(team_ids)} group by person_id) group by level"
    )
    if res is None:
        return None
    by_level = {int(r[0]): r[1] for r in res}
    return [sum(v for lvl, v in by_level.items() if lvl >= i + 1) for i in range(len(steps))]


def people_per_event(events: list[str], days, team_ids: list[int]) -> dict[str, int] | None:
    res = hogql(
        f"select event, count(distinct person_id) from events where {_when(days)} and event in {_in(events)}"
        f"{team_filter(team_ids)} group by event"
    )
    return None if res is None else {r[0]: r[1] for r in res}


def top_events(days, team_ids: list[int], limit: int = 15) -> list[list] | None:
    return hogql(
        f"select event, count(distinct person_id) p from events where {_when(days)} and event not in {_in(NOISE_EVENTS)} "
        f"and not startsWith(event, '$') {team_filter(team_ids)} group by event order by p desc limit {int(limit)}"
    )


def entry_kinds(days, team_ids: list[int]) -> list[list] | None:
    return hogql(
        f"select coalesce(properties.kind, 'none') k, count(distinct person_id) from events where event='deeplink_open' and {_when(days)}"
        f"{team_filter(team_ids)} group by k order by 2 desc limit 8"
    )


def stickiness(team_ids: list[int]) -> dict[int, int] | None:
    res = hogql(
        "select days, count() from (select person_id, count(distinct toDate(timestamp)) days from events where timestamp > now() - interval 7 day "
        f"and event in {_in(ACTIVE_EVENTS)}{team_filter(team_ids)} group by person_id) group by days order by days"
    )
    return None if res is None else {int(r[0]): r[1] for r in res}


def first_touch() -> dict[str, dict] | None:
    """Per distinct_id: the first launch source, link kind and city the app saw."""
    res = hogql(
        "select distinct_id, argMin(properties.launch_source, timestamp), argMin(properties.kind, timestamp), argMin(properties.city, timestamp), "
        "toString(min(timestamp)) from events where event in ('deeplink_open','app_opened') and startsWith(distinct_id, 'tg_') group by distinct_id"
    )
    if res is None:
        return None
    return {r[0]: {"launch": r[1] or "", "kind": r[2] or "", "city": (r[3] or "").title(), "at": r[4]} for r in res}


def person_events(telegram_id: int, limit: int = 300) -> list[dict] | None:
    res = hogql(
        f"select toString(timestamp), event, properties.source, properties.kind, `$session_id`, properties.city, properties.side from events where distinct_id = 'tg_{int(telegram_id)}' "
        f"and event not in {_in(NOISE_EVENTS)} order by timestamp desc limit {int(limit)}",
        ttl=60,
    )
    if res is None:
        return None
    return [
        {"at": r[0], "event": r[1], "source": r[2] or "", "kind": r[3] or "", "session": r[4] or "", "city": r[5] or "", "side": (r[6] if len(r) > 6 else "") or ""}
        for r in res
    ]


def last_job_runs() -> dict[str, str] | None:
    res = hogql("select event, toString(max(timestamp)) from events where event in ('review_cycle','ingest_cycle','publish_cycle') and timestamp > now() - interval 3 day group by event")
    return None if res is None else {r[0]: r[1] for r in res}


# ---------------------------------------------------------------- Pulse v2 engagement (2026-12-10)
# Every Mini App and bot event carries `side` (housing or courier): the bot webhooks set it, the app registers it.
SIDES = ("housing", "courier")


def active_by_side(team_ids: list[int]) -> dict | None:
    """Active people in the last 1 / 7 / 30 days, for all and per side: {"all": {"d1", "d7", "d30"}, "housing": ..., "courier": ...}."""
    cols = []
    for side in ("", *SIDES):
        cond = f" and properties.side = '{side}'" if side else ""
        cols += [f"uniqIf(person_id, timestamp > now() - interval {n} day{cond})" for n in (1, 7, 30)]
    res = hogql(f"select {', '.join(cols)} from events where timestamp > now() - interval 30 day and event in {_in(ACTIVE_EVENTS)}{team_filter(team_ids)}")
    if not res:
        return None
    row = res[0]
    return {name: {"d1": row[i * 3], "d7": row[i * 3 + 1], "d30": row[i * 3 + 2]} for i, name in enumerate(("all", *SIDES))}


def active_per_day_by_side(days, team_ids: list[int]) -> dict[str, dict[str, int]] | None:
    """{day: {"all", "housing", "courier"}} distinct active people per Toronto day."""
    res = hogql(
        f"select toString(toDate(timestamp)) d, uniq(person_id), uniqIf(person_id, properties.side = 'housing'), uniqIf(person_id, properties.side = 'courier') "
        f"from events where {_when(days)} and event in {_in(ACTIVE_EVENTS)}{team_filter(team_ids)} group by d order by d"
    )
    return None if res is None else {r[0]: {"all": r[1], "housing": r[2], "courier": r[3]} for r in res}


def _sessions_sql(days, team_ids: list[int]) -> str:
    return (
        "select `$session_id` sid, toString(toDate(min(timestamp))) d, dateDiff('second', min(timestamp), max(timestamp)) secs, count() n "
        f"from events where {_when(days)} and `$session_id` is not null and `$session_id` != '' and event not in {_in(NOISE_EVENTS)}"
        f"{team_filter(team_ids)} group by sid"
    )


def sessions(days, team_ids: list[int]) -> dict | None:
    """Mini App sessions from posthog-js `$session_id`: per day count, and the window's median length and events per session."""
    per_day = hogql(f"select d, count() from ({_sessions_sql(days, team_ids)}) group by d order by d")
    total = hogql(f"select count(), quantile(0.5)(secs), avg(n), quantile(0.5)(n) from ({_sessions_sql(days, team_ids)})")
    if per_day is None or not total:
        return None
    count, median_secs, avg_events, median_events = total[0]
    return {
        "per_day": {r[0]: r[1] for r in per_day},
        "count": count or 0,
        "median_secs": round(median_secs or 0),
        "avg_events": round(avg_events or 0, 1),
        "median_events": round(median_events or 0),
    }


def retention(team_ids: list[int], weeks: int = 7) -> list[dict] | None:
    """Weekly cohorts by the week of a person's first active event: people, then the share active in week 0..weeks-1.

    Weeks start on Sunday (ClickHouse toStartOfWeek default). Returns the last `weeks` cohorts, oldest first.
    """
    active = f"event in {_in(ACTIVE_EVENTS)}{team_filter(team_ids)}"
    res = hogql(
        "select toString(c.cohort), intDiv(dateDiff('day', c.cohort, a.wk), 7) n, count(distinct a.pid) from "
        f"(select person_id pid, toStartOfWeek(min(timestamp)) cohort from events where {active} group by pid) c "
        f"join (select distinct person_id pid, toStartOfWeek(timestamp) wk from events where timestamp > now() - interval {int(weeks) * 7 + 7} day and {active}) a "
        f"on a.pid = c.pid where c.cohort >= toStartOfWeek(now() - interval {(int(weeks) - 1) * 7} day) group by c.cohort, n order by c.cohort, n"
    )
    if res is None:
        return None
    cohorts: dict[str, dict[int, int]] = {}
    for week, n, people in res:
        cohorts.setdefault(week[:10], {})[int(n)] = people
    out = []
    for week in sorted(cohorts):
        size = cohorts[week].get(0, 0)
        out.append({"week": week, "size": size, "cells": [(cohorts[week].get(i), round(cohorts[week][i] * 100 / size) if size and i in cohorts[week] else None) for i in range(weeks)]})
    return out


def event_counts(events: list[str], days, team_ids: list[int]) -> dict[str, int] | None:
    """{event: count()} over the window (events, not people)."""
    res = hogql(f"select event, count() from events where {_when(days)} and event in {_in(events)}{team_filter(team_ids)} group by event")
    return None if res is None else {r[0]: r[1] for r in res}


# ---------------------------------------------------------------- Pulse v2 website (2026-12-10)
# The public site sends anonymous events (site/src/components/Analytics.astro): one random id per browser tab, `site = 'public'`.
SITE = "properties.site = 'public'"


def site_stats(span) -> dict | None:
    """Website numbers over the window: totals, per day, top pages, CTA clicks and outbound Telegram clicks. None when PostHog is down."""
    totals = hogql(
        "select uniqIf(distinct_id, event = '$pageview'), countIf(event = '$pageview'), countIf(event = 'cta_click'), "
        "countIf(event = 'outbound_telegram'), uniqIf(distinct_id, event = 'outbound_telegram') "
        f"from events where {_when(span)} and {SITE}"
    )
    if not totals:
        return None
    per_day = hogql(
        f"select toString(toDate(timestamp)) d, uniq(distinct_id), count() from events where {_when(span)} and {SITE} and event = '$pageview' group by d order by d"
    )
    pages = hogql(
        f"select properties.$pathname p, count() n, uniq(distinct_id) from events where {_when(span)} and {SITE} and event = '$pageview' group by p order by n desc limit 20"
    )
    ctas = hogql(
        f"select properties.target t, properties.label l, count() n, uniq(distinct_id) from events where {_when(span)} and {SITE} and event = 'cta_click' "
        "group by t, l order by n desc limit 20"
    )
    outbound = hogql(
        f"select properties.handle h, properties.start s, count() n, uniq(distinct_id) from events where {_when(span)} and {SITE} and event = 'outbound_telegram' "
        "group by h, s order by n desc limit 20"
    )
    t = totals[0]
    return {
        "visitors": t[0], "pageviews": t[1], "cta": t[2], "outbound": t[3], "outbound_people": t[4],
        "per_day": {r[0]: {"visitors": r[1], "pageviews": r[2]} for r in per_day or []},
        "pages": [{"path": r[0] or "/", "views": r[1], "visitors": r[2]} for r in pages or []],
        "ctas": [{"target": r[0] or "", "label": r[1] or "", "clicks": r[2], "people": r[3]} for r in ctas or []],
        "outbound_rows": [{"handle": r[0] or "", "start": r[1] or "", "clicks": r[2], "people": r[3]} for r in outbound or []],
    }
