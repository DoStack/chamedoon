"""The `agent_activity` view: one shape for everything every agent did.

Columns: ts, agent, actor, action, target_kind, target_id, target_label, outcome, metrics (jsonb), link, reason, ref.
Built from the tables that already keep the work, so history goes back to their first row. A part whose tables do not
exist yet (Source Scout lives on its own branch) is left out and joins on the next migrate, because the view is rebuilt
after every `migrate` (apps.ActivityConfig.ready). Postgres only; pulse_ro gets SELECT on the view.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

VIEW = "agent_activity"

COLS = "ts, agent, actor, action, target_kind, target_id, target_label, outcome, metrics, link, reason, ref"


def _group_label(alias: str) -> str:
    return (f"case when coalesce({alias}.username, '') <> '' then '@' || {alias}.username "
            f"else coalesce(nullif({alias}.title, ''), 'c/' || {alias}.chat_id::text) end")


PARTS: list[tuple[tuple[str, ...], str]] = [
    # 1. DMs: first messages and their result (queued ones are not done yet)
    (("outreach_outreachmessage",), """
select coalesce(m.sent_at, m.updated_at), 'dm', coalesce(a.name, 'unknown'), 'dm_' || lower(m.kind), 'person',
       m.recipient_username::text, '@' || m.recipient_username,
       case m.status when 'SENT' then case when m.replied_at is not null then 'replied' else 'sent' end
                     when 'SKIPPED' then 'skipped' when 'HELD' then 'held' when 'FAILED' then 'failed' else lower(m.status) end,
       jsonb_strip_nulls(jsonb_build_object('kind', m.kind, 'city', nullif(m.city, ''), 'replied_at', m.replied_at, 'member_at', m.member_at,
                                            'text', left(m.text, 200))),
       case when m.recipient_username <> '' then 'https://t.me/' || m.recipient_username else '' end,
       coalesce(nullif(m.error_code, ''), ''), 'outreach_outreachmessage:' || m.id
from outreach_outreachmessage m left join outreach_outreachaccount a on a.id = m.account_id
where m.status in ('SENT', 'SKIPPED', 'HELD', 'FAILED')"""),
    # 1b. every chat line (ours and theirs); Telegram has no link into a private chat, so the link is the person's profile
    (("outreach_outreachturn",), """
select t.created_at, 'dm', a.name, case when t.direction = 'out' then 'dm_reply' else 'dm_inbound' end, 'person',
       coalesce(c.username, ''), case when coalesce(c.username, '') <> '' then '@' || c.username else 'user ' || c.telegram_user_id end,
       case when t.direction = 'out' then 'sent' else 'received' end,
       jsonb_strip_nulls(jsonb_build_object('chat', c.id, 'agent_action', nullif(t.action, ''), 'text', left(t.text, 200))),
       case when coalesce(c.username, '') <> '' then 'https://t.me/' || c.username else '' end,
       coalesce(t.action, ''), 'outreach_outreachturn:' || t.id
from outreach_outreachturn t join outreach_outreachconversation c on c.id = t.conversation_id join outreach_outreachaccount a on a.id = c.account_id
where t.status = 'done' or t.direction = 'in'"""),
    # 1c. account events: holds, pauses, switches
    (("outreach_outreachaccountevent",), """
select e.created_at, 'dm', a.name, 'account:' || e.code, 'account', a.id::text, a.name,
       case when e.code ilike any (array['%flood%', '%pause%', '%limit%', '%hold%', '%ban%']) then 'held' else 'ok' end,
       jsonb_build_object('by', e.actor), '', e.detail, 'outreach_outreachaccountevent:' || e.id
from outreach_outreachaccountevent e join outreach_outreachaccount a on a.id = e.account_id"""),
    # 2. ad-group lane forwards (sent and failed), with the post's view stages and the stay checks
    (("adminyar_adforward", "adminyar_adforwardview"), f"""
select coalesce(f.done_at, f.due_at), 'adlane', f.account, 'forward', 'group', g.id::text, {_group_label('g')},
       case when f.status = 'failed' then 'failed'
            when l.stay_1h is false or l.stay_24h is false or l.stay_72h is false or l.alive is false then 'removed'
            else 'sent' end,
       jsonb_strip_nulls(jsonb_build_object('channel', c.username, 'post_id', f.message_ids->>0, 'kind', f.kind, 'views', v.stages,
                                            'stay_1h', l.stay_1h, 'stay_24h', l.stay_24h, 'stay_72h', l.stay_72h,
                                            'tries', jsonb_array_length(coalesce(f.tries, '[]'::jsonb)))),
       case when f.group_message_id is null then ''
            when coalesce(g.username, '') <> '' then 'https://t.me/' || g.username || '/' || f.group_message_id
            else 'https://t.me/c/' || g.chat_id || '/' || f.group_message_id end,
       coalesce(f.error, ''), 'adminyar_adforward:' || f.id
from adminyar_adforward f join adminyar_targetgroup g on g.id = f.group_id join home_homechannel c on c.id = f.channel_id
left join adminyar_forwardlog l on l.id = f.forward_id
left join (select ad_forward_id, jsonb_object_agg(stage, views) stages from adminyar_adforwardview where views is not null group by 1) v
       on v.ad_forward_id = f.id
where f.status in ('sent', 'failed')"""),
    # 2b. other forwards (missions, admins)
    (("adminyar_forwardlog",), f"""
select l.posted_at, 'adlane', coalesce(nullif(l.account, ''), l.source), 'forward_' || l.source, 'group', g.id::text, {_group_label('g')},
       case when l.alive is false then 'removed' else 'sent' end,
       jsonb_strip_nulls(jsonb_build_object('channel', c.username, 'post_id', l.channel_message_id, 'views_start', l.views_start, 'views_24h', l.views_24h)),
       case when coalesce(g.username, '') <> '' then 'https://t.me/' || g.username || '/' || l.group_message_id
            else 'https://t.me/c/' || g.chat_id || '/' || l.group_message_id end,
       coalesce(l.check_note, ''), 'adminyar_forwardlog:' || l.id
from adminyar_forwardlog l join adminyar_targetgroup g on g.id = l.group_id left join home_homechannel c on c.id = l.channel_id
where l.source <> 'ad'"""),
    # 3. Group Scout decisions, with the judge score and its parts on each judged decision
    (("outreach_outreachgroupevent",), """
select e.created_at, 'group_scout', e.actor, case when e.judge is not null then 'judge' when e.from_state = e.to_state then 'note' else 'move' end,
       'group', g.id::text, coalesce('@' || nullif(g.username, ''), g.title),
       coalesce(nullif(e.to_state, ''), 'note'),
       coalesce(e.judge, '{}'::jsonb) || jsonb_strip_nulls(jsonb_build_object('from', nullif(e.from_state, ''), 'city', nullif(g.city, ''))),
       case when coalesce(g.username, '') <> '' then 'https://t.me/' || g.username else '' end,
       e.reason, 'outreach_outreachgroupevent:' || e.id
from outreach_outreachgroupevent e join outreach_outreachgroup g on g.id = e.group_id"""),
    # 3b. Group Scout work in groups (read, join, post, check, ...)
    (("outreach_outreachgroupaction",), """
select coalesce(x.done_at, x.created_at), 'group_scout', a.name, x.kind,
       case when g.id is null then 'query' else 'group' end, coalesce(g.id::text, ''),
       coalesce('@' || nullif(g.username, ''), nullif(g.title, ''), left(x.text, 80), ''),
       case when x.status = 'failed' then 'failed' when x.kind = 'check' and x.alive is false then 'removed'
            when x.kind = 'join' then 'joined' else 'ok' end,
       jsonb_strip_nulls(jsonb_build_object('stage', nullif(x.stage, 0), 'opens', nullif(x.opens, 0), 'alive', x.alive, 'post_kind', nullif(x.post_kind, ''))),
       case when x.tg_message_id is not null and coalesce(g.username, '') <> '' then 'https://t.me/' || g.username || '/' || x.tg_message_id
            when coalesce(g.username, '') <> '' then 'https://t.me/' || g.username else '' end,
       coalesce(x.error, ''), 'outreach_outreachgroupaction:' || x.id
from outreach_outreachgroupaction x join outreach_outreachaccount a on a.id = x.account_id left join outreach_outreachgroup g on g.id = x.group_id
where x.status in ('done', 'failed')"""),
    # 4. Source Scout (joins once its tables exist on main)
    (("outreach_sourceevent", "outreach_sourcecandidate"), """
select e.created_at, 'source_scout', e.actor, e.kind, 'source', coalesce(s.id::text, ''),
       coalesce('@' || nullif(s.username, ''), nullif(s.title, ''), ''),
       coalesce(nullif(e.to_state, ''), e.kind),
       jsonb_strip_nulls(jsonb_build_object('from', nullif(e.from_state, ''), 'city', nullif(s.city, ''), 'coverage_pct', s.coverage_pct, 'judge', s.judge)),
       case when coalesce(s.username, '') <> '' then 'https://t.me/' || s.username else '' end,
       e.reason, 'outreach_sourceevent:' || e.id
from outreach_sourceevent e left join outreach_sourcecandidate s on s.id = e.candidate_id"""),
    # 5. home posts engine
    (("home_homefeedpost",), """
select coalesce(p.sent_at, p.created_at), 'home_posts', 'home bot', 'post_' || p.kind, 'channel', c.id::text, '@' || c.username,
       p.status,
       jsonb_strip_nulls(jsonb_build_object('text_version', coalesce(p.version_override, p.version), 'views', p.views, 'views_at', p.views_at, 'hour', p.hour)),
       case when p.message_id is not null then 'https://t.me/' || c.username || '/' || p.message_id else '' end,
       coalesce(p.error, ''), 'home_homefeedpost:' || p.id
from home_homefeedpost p join home_homechannel c on c.id = p.channel_id
where p.status not in ('draft', 'asked', 'approved')"""),
    # 6-8. what only this app keeps: crawl runs, Instagram, host health
    (("activity_agentevent",), """
select ts, agent, actor, action, target_kind, target_id, target_label, outcome, metrics, link, reason, 'activity_agentevent:' || id
from activity_agentevent"""),
]


def _existing(cursor, tables: set[str]) -> set[str]:
    cursor.execute("select table_name from information_schema.tables where table_schema = current_schema() and table_name = any(%s)", [list(tables)])
    return {row[0] for row in cursor.fetchall()}


def _has_column(cursor, table: str, column: str) -> bool:
    cursor.execute("select 1 from information_schema.columns where table_schema = current_schema() and table_name = %s and column_name = %s", [table, column])
    return cursor.fetchone() is not None


def build_sql(present: set[str], *, judge_column: bool = True, stay_columns: bool = True) -> str:
    parts = []
    for tables, sql in PARTS:
        if not set(tables) <= present:
            continue
        if "e.judge" in sql and not judge_column:
            continue
        if "stay_24h" in sql and not stay_columns:
            continue
        parts.append(f"({sql.strip()})")
    typed = (f"select ts::timestamptz ts, agent::text agent, actor::text actor, action::text action, target_kind::text target_kind, "
             f"target_id::text target_id, target_label::text target_label, outcome::text outcome, metrics::jsonb metrics, link::text link, "
             f"reason::text reason, ref::text ref from (\n" + "\nunion all\n".join(parts) + f"\n) as x({COLS})")
    return typed


def rebuild(connection) -> list[str]:
    """Drop and create the view from the parts whose tables exist; grant it to pulse_ro. Returns the tables it read."""
    if connection.vendor != "postgresql":
        return []
    from django.db import transaction

    needed = {t for tables, _ in PARTS for t in tables}
    with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
        present = _existing(cursor, needed)
        if "activity_agentevent" not in present:
            return []
        sql = build_sql(
            present,
            judge_column=_has_column(cursor, "outreach_outreachgroupevent", "judge"),
            stay_columns=_has_column(cursor, "adminyar_forwardlog", "stay_24h"),
        )
        cursor.execute(f"drop view if exists {VIEW}")
        cursor.execute(f"create view {VIEW} as {sql}")
        cursor.execute("select 1 from pg_roles where rolname = 'pulse_ro'")
        if cursor.fetchone():
            cursor.execute(f"grant select on {VIEW} to pulse_ro")
            cursor.execute("grant select on activity_agentevent to pulse_ro")
    return sorted(present)


def rebuild_after_migrate(sender, using="default", **kwargs) -> None:
    from django.db import connections

    try:
        rebuild(connections[using])
    except Exception:  # noqa: BLE001 - a broken view must not break migrate; Pulse shows the error instead
        logger.exception("activity: could not rebuild %s", VIEW)
