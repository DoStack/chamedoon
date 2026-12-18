"""Source scout numbers for the Sources page: per city counts, unique listings per week, coverage, the funnel, and every source with its reason.

Read only (Pulse role), bound SQL only. A "unique listing" is an accepted listing that is not a duplicate of another (canonical is null).
"""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

from outreach.scout import caps, cities
from pulse.agent_page import _clip
from pulse.db import one, rows, value
from pulse.views import _local

STATES = ("found", "judging", "passed", "failed", "trial", "active", "off", "skipped")
LIMIT_SOURCES = 200
LIMIT_EVENTS = 80
WEEKS = 8

STATE_SQL = "select city, state, count(*) n from outreach_sourcecandidate group by 1, 2"
WEEK_SQL = """
select date_trunc('week', p.posted_at)::date wk, count(*) n
from home_homelisting l join home_homepost p on p.id = l.post_id
where p.status = 'accepted' and l.canonical_id is null and p.posted_at >= %(since)s and l.city = any(%(spellings)s)
group by 1 order by 1
"""
SOURCE_SQL = """
select c.id, c.username, c.title, c.city, c.members, c.found_by, c.found_detail, c.state, c.reason, c.forced_off, c.coverage_pct,
       c.trial_started_at, c.off_at, c.created_at, c.updated_at, c.judge, s.id source_id,
       (select count(*) from home_homepost p where p.source_id = c.source_id and p.posted_at >= %(since)s and p.status = 'accepted') accepted
from outreach_sourcecandidate c left join home_homesource s on s.id = c.source_id
where (%(city)s = '' or c.city = %(city)s) and (%(state)s = '' or c.state = %(state)s)
order by (c.state = 'active') desc, (c.state = 'trial') desc, c.updated_at desc limit %(limit)s
"""
EVENT_SQL = """
select e.created_at at, e.kind, e.from_state, e.to_state, e.reason, e.actor, c.id candidate_id, c.username, c.title
from outreach_sourceevent e left join outreach_sourcecandidate c on c.id = e.candidate_id
where (%(candidate)s = 0 or e.candidate_id = %(candidate)s)
order by e.created_at desc, e.id desc limit %(limit)s
"""


def has_tables() -> bool:
    return bool(value("select count(*) from information_schema.tables where table_name = 'outreach_sourcecandidate'"))


def city_rows(now=None) -> list[dict]:
    """One row per scout city: counts by state, unique listings per week (last WEEKS weeks), this week's number and average coverage."""
    now = now or timezone.now()
    counts: dict[tuple[str, str], int] = {(r["city"], r["state"]): r["n"] for r in rows(STATE_SQL)}
    out = []
    for city in cities.CITIES:
        weeks = {r["wk"]: r["n"] for r in rows(WEEK_SQL, {"since": now - timedelta(weeks=WEEKS), "spellings": cities.spellings(city)})}
        ordered = sorted(weeks)[-WEEKS:]
        series = [weeks[w] for w in ordered]
        cov = one("select avg(coverage_pct)::int v from outreach_sourcecandidate where city = %(city)s and coverage_pct is not null", {"city": city})
        out.append({
            "city": city,
            "active": counts.get((city, "active"), 0),
            "trial": counts.get((city, "trial"), 0),
            "off": counts.get((city, "off"), 0),
            "waiting": sum(counts.get((city, s), 0) for s in ("found", "judging", "passed")),
            "series": series,
            "trend": " ".join(str(n) for n in series[-WEEKS:]) or "—",
            "week": series[-1] if series else 0,
            "coverage": cov["v"] if cov and cov["v"] is not None else None,
        })
    return out


def funnel() -> list[tuple[str, int]]:
    """Found -> judged -> trial -> active, all time, from the event log and the candidate states."""
    found = value("select count(*) from outreach_sourcecandidate") or 0
    judged = value("select count(distinct candidate_id) from outreach_sourceevent where kind = 'judged'") or 0
    trial = value("select count(distinct candidate_id) from outreach_sourceevent where kind in ('trial_start', 'trial_keep')") or 0
    active = value("select count(*) from outreach_sourcecandidate where state = 'active'") or 0
    return [("Found", found), ("Judged", judged), ("Trial", trial), ("Active", active)]


def source_rows(city: str = "", state: str = "") -> list[dict]:
    city = city if city in cities.CITIES else ""
    state = state if state in STATES else ""
    since = timezone.now() - timedelta(days=7)
    found = rows(SOURCE_SQL, {"city": city, "state": state, "since": since, "limit": LIMIT_SOURCES})
    for row in found:
        row["name"] = f"@{row['username']}" if row["username"] else (row["title"] or f"#{row['id']}")
        row["link"] = f"https://t.me/{row['username']}" if row["username"] else ""
        row["reason"] = _clip(row["reason"], 240)
        row["updated_local"] = _local(row["updated_at"])
        row["trial_local"] = _local(row["trial_started_at"]) if row["trial_started_at"] else ""
    return found


def event_rows(candidate_id: int = 0) -> list[dict]:
    found = rows(EVENT_SQL, {"candidate": int(candidate_id or 0), "limit": LIMIT_EVENTS})
    for row in found:
        row["name"] = f"@{row['username']}" if row["username"] else (row["title"] or "—")
        row["reason"] = _clip(row["reason"], 240)
        row["local"] = _local(row["at"])
    return found


def state_counts() -> dict[str, int]:
    counts = {r["state"]: r["n"] for r in rows("select state, count(*) n from outreach_sourcecandidate group by 1")}
    return {s: counts.get(s, 0) for s in STATES}


def scout_state() -> dict:
    """The scout job's switch, pause and today's caps usage."""
    row = one(
        "select scout_enabled, scout_paused_until, scout_pause_reason, scout_trials_per_day, scout_max_trials, scout_trial_review_pct, "
        "scout_judge_tokens_per_day, scout_joins_per_day, scout_trial_days, scout_keep_per_week, scout_max_reject_pct, scout_dead_days, scout_recheck_days "
        "from outreach_outreachsettings order by id limit 1"
    ) or {}
    today = one("select found, judged, passed, trials, kept, dropped, joins, tokens from outreach_scoutdaily where day = %(day)s", {"day": caps.today(timezone.now())}) or {}
    until = row.get("scout_paused_until")
    paused = bool(until and until > timezone.now())
    state = "off" if not row.get("scout_enabled") else (f"paused: {row.get('scout_pause_reason') or 'judge endpoint'}" if paused else "on")
    return {"state": state, "row": row, "today": today, "trials_now": value("select count(*) from outreach_sourcecandidate where state = 'trial'") or 0}
