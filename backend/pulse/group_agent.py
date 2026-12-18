"""Group agent numbers for the Promo page: every outside group the agent found, and every decision it took.

Read only (Pulse role), bound SQL only. The same rules the agent uses: a post "survived" when its 10 minute / 24 hour
check found it still there; "opens" are Mini App opens by the post's own start parameter (home_homeentry); "starts"
are people who started the bot with that same parameter.
"""

from __future__ import annotations

from django.utils import timezone

from pulse.agent_page import _clip
from pulse.db import rows, value
from pulse.views import _local

LIMIT_GROUPS = 200
LIMIT_EVENTS = 80
STATES = ("found", "checking", "joined", "trial", "active", "resting", "asked_admin", "dropped")

GROUP_SQL = """
select g.id, g.title, g.username, g.city, g.state, g.reason, g.stopped, g.members, g.score, g.iranian_score, g.can_post, g.competitor, g.alive, g.topic, g.judge_reason, g.found_by, g.created_at, g.joined_at, g.last_post_at,
       a.name account,
       (select count(*) from outreach_outreachgroupaction x where x.group_id = g.id and x.kind in ('post', 'reply') and x.status = 'done'
           and x.done_at >= %(since)s and x.done_at < %(until)s) posts,
       (select count(*) from outreach_outreachgroupaction x where x.group_id = g.id and x.kind = 'check' and x.stage = 1 and x.status = 'done'
           and x.alive and x.parent_id in (select p.id from outreach_outreachgroupaction p where p.group_id = g.id and p.done_at >= %(since)s and p.done_at < %(until)s)) alive10,
       (select count(*) from outreach_outreachgroupaction x where x.group_id = g.id and x.kind = 'check' and x.stage = 3 and x.status = 'done'
           and x.alive and x.parent_id in (select p.id from outreach_outreachgroupaction p where p.group_id = g.id and p.done_at >= %(since)s and p.done_at < %(until)s)) alive24,
       (select count(*) from outreach_outreachgroupaction x where x.group_id = g.id and x.kind = 'check' and x.stage = 3 and x.status = 'done'
           and x.alive is false and x.parent_id in (select p.id from outreach_outreachgroupaction p where p.group_id = g.id and p.done_at >= %(since)s and p.done_at < %(until)s)) gone24,
       (select count(*) from home_homeentry h where h.created_at >= %(since)s and h.created_at < %(until)s and h.start_param <> ''
           and h.start_param in (select p.start_param from outreach_outreachgroupaction p where p.group_id = g.id and p.start_param <> '')) opens,
       (select count(distinct b.telegram_user_id) from users_botstart b where b.started_at >= %(since)s and b.started_at < %(until)s and b.payload <> ''
           and b.payload in (select p.start_param from outreach_outreachgroupaction p where p.group_id = g.id and p.start_param <> '')) starts
from outreach_outreachgroup g left join outreach_outreachaccount a on a.id = g.account_id
where (%(state)s = '' or g.state = %(state)s) and (%(city)s = '' or g.city = %(city)s) and (%(topic)s = '' or g.topic = %(topic)s)
  and (%(found_by)s = '' or g.found_by = %(found_by)s)
order by (g.state = 'dropped'), g.score desc, g.id desc
limit %(limit)s
"""

EVENT_SQL = """
select e.created_at at, e.from_state, e.to_state, e.reason, e.actor, e.seen, g.id group_id, g.title, g.username
from outreach_outreachgroupevent e join outreach_outreachgroup g on g.id = e.group_id
where e.created_at >= %(since)s and e.created_at < %(until)s and (%(group)s = 0 or e.group_id = %(group)s)
order by e.created_at desc, e.id desc limit %(limit)s
"""


def group_rows(since, until, state: str = "", city: str = "", topic: str = "", found_by: str = "") -> list[dict]:
    state = state if state in STATES else ""
    found = rows(GROUP_SQL, {"since": since, "until": until, "state": state, "city": city, "topic": topic, "found_by": found_by, "limit": LIMIT_GROUPS})
    for row in found:
        row["link"] = f"https://t.me/{row['username']}" if row["username"] else ""
        row["name"] = row["title"] or row["username"] or f"#{row['id']}"
        row["reason"] = _clip(row["reason"], 200)
        row["judge"] = _clip(row["judge_reason"], 160)
        row["joined_local"] = _local(row["joined_at"]) if row["joined_at"] else ""
    return found


def state_counts() -> dict[str, int]:
    counts = {row["state"]: row["n"] for row in rows("select state, count(*) n from outreach_outreachgroup group by 1")}
    return {state: counts.get(state, 0) for state in STATES}


def event_rows(since, until, group_id: int = 0) -> list[dict]:
    found = rows(EVENT_SQL, {"since": since, "until": until, "group": int(group_id or 0), "limit": LIMIT_EVENTS})
    for row in found:
        row["name"] = row["title"] or row["username"] or f"#{row['group_id']}"
        row["reason"] = _clip(row["reason"], 240)
        row["seen"] = _clip(row["seen"], 300)
        row["local"] = _local(row["at"])
    return found


def totals(group_list: list[dict]) -> dict:
    return {key: sum(row[key] for row in group_list) for key in ("posts", "alive10", "alive24", "gone24", "opens", "starts")}


def switch_state() -> str:
    """"on", or why the whole group job is stopped, in words."""
    row = rows("select groups_enabled, groups_paused_until from outreach_outreachsettings order by id limit 1")
    if not row:
        return "off"
    if not row[0]["groups_enabled"]:
        return "off (global switch)"
    until = row[0]["groups_paused_until"]
    return f"stopped until {_local(until)}" if until and until > timezone.now() else "on"


def has_tables() -> bool:
    return bool(value("select count(*) from information_schema.tables where table_name = 'outreach_outreachgroup'"))


def filter_options() -> dict[str, list[str]]:
    """The values of the city, topic and found-by filters, from what is stored."""
    return {
        "city": [r["v"] for r in rows("select distinct city v from outreach_outreachgroup where city <> '' order by 1")],
        "topic": [r["v"] for r in rows("select distinct topic v from outreach_outreachgroup where topic <> '' order by 1")],
        "found_by": [r["v"] for r in rows("select distinct found_by v from outreach_outreachgroup where found_by <> '' order by 1")],
    }
