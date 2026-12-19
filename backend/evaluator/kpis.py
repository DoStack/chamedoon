"""Deterministic KPIs per agent for one window. These numbers decide; nothing the judge says changes them.

Every function reads existing tables with bound parameters and returns {"kpis": {...}, "main": name, "n": sample size}.
Agents whose data does not exist yet return {"na": reason}; Instagram and host health read activity_agentevent (the agent_activity view's table).
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import connection

TZ = ZoneInfo("America/Toronto")


def week_bounds(week_start: date) -> tuple[datetime, datetime]:
    start = datetime.combine(week_start, time.min, tzinfo=TZ)
    return start, start + timedelta(days=7)


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _rows(sql: str, params: list | tuple = ()) -> list[tuple]:
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def _one(sql: str, params: list | tuple = ()):
    rows = _rows(sql, params)
    return rows[0] if rows else None


def _pct(part, whole) -> float | None:
    return round(100.0 * part / whole, 1) if whole else None


def _num(value) -> float | None:
    return None if value is None else round(float(value), 2)


def dm(s: datetime, e: datetime) -> dict:
    sent, replied, positive, bot, stopped = _one(
        """select count(*), count(replied_at), count(replied_at) filter (where stopped_at is null),
                  count(bot_started_at), count(stopped_at)
           from outreach_outreachmessage where status = 'SENT' and sent_at >= %s and sent_at < %s""",
        [s, e],
    )
    problems = _one(
        "select count(*) filter (where status in ('FAILED','HELD')) from outreach_outreachmessage where created_at >= %s and created_at < %s",
        [s, e],
    )[0]
    (flood,) = _one("select count(*) from outreach_outreachaccountevent where code like 'PEER_FLOOD%%' and created_at >= %s and created_at < %s", [s, e])
    return {
        "kpis": {
            "sent": sent,
            "reply_rate": _pct(replied, sent),
            "positive_reply_pct": _pct(positive, replied),
            "bot_starts": bot,
            "stopped_or_blocked": stopped,
            "failed_or_held": problems,
            "peer_flood": flood,
        },
        "main": "reply_rate",
        "n": sent,
        "stop": {"peer_flood": flood},
    }


def adlane(s: datetime, e: datetime) -> dict:
    n, stayed, checked, alive, dead, gain = _one(
        """select count(*), count(*) filter (where stay_1h), count(stay_1h),
                  count(*) filter (where alive), count(*) filter (where alive is false),
                  avg(views_24h - views_start) filter (where views_24h is not null and views_start is not null)
           from adminyar_forwardlog where kind <> '' and posted_at >= %s and posted_at < %s""",
        [s, e],
    )
    sent, failed, ontime = _one(
        """select count(*) filter (where status = 'sent'), count(*) filter (where status = 'failed'),
                  count(*) filter (where status = 'sent' and done_at <= due_at + interval '30 minutes')
           from adminyar_adforward where due_at >= %s and due_at < %s""",
        [s, e],
    )
    (stops,) = _one("select count(*) from adminyar_targetgroup where ad_stopped_at >= %s and ad_stopped_at < %s", [s, e])
    return {
        "kpis": {
            "forwards": n,
            "view_gain_24h": _num(gain),
            "stay_1h_pct": _pct(stayed, checked),
            "removed": dead,
            "removal_pct": _pct(dead, alive + dead),
            "groups_stopped": stops,
            "on_time_pct": _pct(ontime, sent),
            "failed": failed,
        },
        "main": "view_gain_24h",
        "n": n,
        "stop": {"removed": dead, "groups_stopped": stops},
    }


def group_scout(s: datetime, e: datetime) -> dict:
    found, joined, active, dropped = _one(
        """select count(*) filter (where created_at >= %s and created_at < %s),
                  count(*) filter (where joined_at >= %s and joined_at < %s),
                  count(*) filter (where state = 'active' and joined_at >= %s and joined_at < %s),
                  count(*) filter (where state = 'dropped' and state_at >= %s and state_at < %s)
           from outreach_outreachgroup""",
        [s, e] * 4,
    )
    good_later_bad = _one(
        """select count(*) from outreach_outreachgroup
           where iranian_score >= 70 and judged_at >= %s and judged_at < %s and state = 'dropped'""",
        [s, e],
    )[0]
    (tokens,) = _one("select coalesce(sum(tokens), 0) from outreach_scoutdaily where day >= %s and day < %s", [s.date(), e.date()])
    return {
        "kpis": {
            "found": found,
            "joined": joined,
            "active": active,
            "found_to_active_pct": _pct(active, found),
            "judged_good_then_dropped": good_later_bad,
            "dropped": dropped,
            "tokens_per_active": round(tokens / active) if active else None,
        },
        "main": "found_to_active_pct",
        "n": found,
        "stop": {},
    }


def source_scout(s: datetime, e: datetime) -> dict:
    found, passed, failed, kept, off = _one(
        """select count(*) filter (where created_at >= %s and created_at < %s),
                  count(*) filter (where state = 'passed' and updated_at >= %s and updated_at < %s),
                  count(*) filter (where state = 'failed' and updated_at >= %s and updated_at < %s),
                  count(*) filter (where state = 'active' and updated_at >= %s and updated_at < %s),
                  count(*) filter (where state = 'off' and off_at >= %s and off_at < %s)
           from outreach_sourcecandidate""",
        [s, e] * 5,
    )
    (new_listings,) = _one(
        "select count(*) from home_homelisting where created_at >= %s and created_at < %s and status = 'active' and canonical_id is null",
        [s, e],
    )
    (dups,) = _one("select count(*) from home_homelisting where created_at >= %s and created_at < %s and canonical_id is not null", [s, e])
    return {
        "kpis": {
            "candidates_found": found,
            "passed_judge": passed,
            "failed_judge": failed,
            "kept_active": kept,
            "switched_off": off,
            "new_unique_listings": new_listings,
            "overlap_pct": _pct(dups, dups + new_listings),
        },
        "main": "new_unique_listings",
        "n": found,
        "stop": {},
    }


def home_posts(s: datetime, e: datetime) -> dict:
    posts, views, rejected, failed = _one(
        """select count(*) filter (where status = 'sent'), avg(views) filter (where status = 'sent'),
                  count(*) filter (where status = 'rejected'), count(*) filter (where status = 'failed')
           from home_homefeedpost where coalesce(sent_at, created_at) >= %s and coalesce(sent_at, created_at) < %s""",
        [s, e],
    )
    (opens,) = _one(
        """select count(*) from home_homeentry where start_param like 'hp\\_%%' and created_at >= %s and created_at < %s""",
        [s, e],
    )
    return {
        "kpis": {
            "posts_sent": posts,
            "avg_views": _num(views),
            "opens_from_posts": opens,
            "opens_per_post": round(opens / posts, 1) if posts else None,
            "rejected_by_checks": rejected,
            "failed": failed,
        },
        "main": "avg_views",
        "n": posts,
        "stop": {},
    }


def crawl(s: datetime, e: datetime) -> dict:
    (accepted,) = _one("select count(*) from home_homelisting where created_at >= %s and created_at < %s", [s, e])
    (needs_review,) = _one("select count(*) from home_homelisting where created_at >= %s and created_at < %s and needs_review", [s, e])
    stale, enabled, errors = _one(
        """select count(*) filter (where enabled and (last_run_at is null or last_run_at < now() - interval '24 hours')),
                  count(*) filter (where enabled), count(*) filter (where enabled and last_error <> '')
           from home_homesource"""
    )
    return {
        "kpis": {
            "listings_created": accepted,
            "needs_review_pct": _pct(needs_review, accepted),
            "sources_enabled": enabled,
            "sources_stale_24h_now": stale,
            "sources_with_error_now": errors,
        },
        "main": "listings_created",
        "n": accepted,
        "stop": {},
    }


def _events(agent: str, s: datetime, e: datetime) -> list[tuple]:
    rows = _rows(
        "select action, outcome, metrics::text from activity_agentevent where agent = %s and ts >= %s and ts < %s",
        [agent, s, e],
    )
    out = []
    for action, outcome, raw in rows:
        try:
            metrics = json.loads(raw) if raw else {}
        except ValueError:
            metrics = {}
        out.append((action, outcome, metrics if isinstance(metrics, dict) else {}))
    return out


def instagram(s: datetime, e: datetime) -> dict:
    rows = _events("instagram", s, e)
    if not rows:
        return {"na": "no Instagram events in this week"}
    published = sum(1 for _, outcome, _ in rows if outcome == "published")
    failed = sum(1 for _, outcome, _ in rows if outcome in ("failed", "error"))
    plans = sum(1 for action, _, _ in rows if action == "plan")
    return {
        "kpis": {"posts_published": published, "failed": failed, "plans": plans, "events": len(rows)},
        "main": "posts_published",
        "n": len(rows),
        "stop": {},
    }


def host_health(s: datetime, e: datetime) -> dict:
    rows = _events("host_health", s, e)
    if not rows:
        return {"na": "no host-health events in this week"}
    alerts = sum(1 for action, _, _ in rows if action == "alert")
    recoveries = [m for action, _, m in rows if action == "recovered"]
    disks = []
    for _, _, m in rows:
        if isinstance(m.get("disk"), (int, float)):
            disks.append(m["disk"])
    # An alert lasts about 10 minutes; a recovery event carries the minutes since the previous one, which is calm time.
    week_minutes = 7 * 24 * 60
    alert_minutes = alerts * 10
    return {
        "kpis": {
            "alerts": alerts,
            "recoveries": len(recoveries),
            "max_disk_pct": max(disks) if disks else None,
            "calm_pct": _pct(max(week_minutes - alert_minutes, 0), week_minutes),
        },
        "main": "calm_pct",
        "n": len(rows),
        "stop": {},
    }


COLLECTORS = {
    "dm": dm,
    "adlane": adlane,
    "group_scout": group_scout,
    "source_scout": source_scout,
    "home_posts": home_posts,
    "crawl": crawl,
    "instagram": instagram,
    "host_health": host_health,
}


def collect(agent: str, s: datetime, e: datetime) -> dict:
    return COLLECTORS[agent](s, e)
