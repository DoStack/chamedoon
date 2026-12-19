"""Pulse, Outreach console: five pages (Overview, Agents, Messages, Groups, Posts) that show the whole outreach machine and carry its controls.

The pages read with bound-parameter SQL in the read-only Pulse role. Pulse never writes. Every button is a small form that posts
to the main site (`/admin/outreach-console/act/`, see config.console_views): that endpoint checks the admin's session, a signed
pass made here for this admin, action and target, and the permission, then runs the app's own logic (outreach.console), which
writes the same audit rows as the old admin pages.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.db import connection, transaction
from django.http import Http404
from django.utils import timezone

from adminyar.adgroups import report, winner, yieldviews
from home.feedposts import stats
from home.models import FeedPostStatus
from outreach.accounts import JOB_FIELDS
from pulse import evaluator_page, group_agent, people, sources_page
from pulse.adgroups_page import KIND_LABEL
from pulse.agent_page import _clip, mask
from pulse.db import one, rows, value
from pulse.feedposts_page import ab_numbers
from pulse.views import TZ, Window, _local, _proxy_user, _render, staff_only

CONSOLE = "/admin/pulse/console/"
ACT_PATH = "/admin/outreach-console/act/"
PAGES = {"console", "console_agents", "console_agent", "console_messages", "console_groups", "console_sources", "console_posts", "console_activity", "console_forwards", "console_evaluator"}
LIMIT = 100

SAID = {"ok": "Done", "noop": "Nothing changed", "err": "Refused"}
WHAT = {
    "account_set": "Account setting",
    "account_pause": "Pause",
    "account_resume": "Resume",
    "message_skip": "Skip message",
    "message_hold": "Hold message",
    "message_send_now": "Send now",
    "chat_take": "Take chat",
    "chat_give_back": "Give chat back",
    "group_stop": "Stop group",
    "group_allow": "Allow group",
    "group_drop": "Forbid group",
    "adgroup_stop": "Stop ad group",
    "adgroup_resume": "Resume ad group",
    "adgroup_allowed": "Ad allowed",
    "post_stop": "Stop post",
    "post_skip": "Skip post",
    "post_again": "Send again",
    "forward_stop": "Stop forward",
    "switch": "Switch",
    "source_stop": "Stop source",
    "source_allow": "Allow source",
    "source_off": "Force source off",
    "scout_set": "Scout setting",
    "eval_label": "Label",
    "eval_stop": "Stop change",
}
CODES = {
    "expired": "the form is older than 2 hours, reload the page",
    "denied": "you do not have the permission",
    "bad_action": "unknown action",
    "bad_target": "unknown target",
    "bad_field": "unknown setting",
    "bad_value": "the value is not allowed",
    "not_found": "it no longer exists",
    "why_required": "write a reason",
    "checks_refused": "the send checks said no, the reason is in the audit log",
    "same": "already like that",
}
NOTE_KEYS = {"said", "what", "code"}


def _user(request):
    user = request.user
    return user if user.is_authenticated else _proxy_user(request)


def _back(request) -> str:
    kept = [(k, v) for k, v in request.GET.items() if k not in NOTE_KEYS]
    query = urlencode(kept)
    return request.path + (f"?{query}" if query else "")


def _banner(request) -> dict | None:
    said = request.GET.get("said", "")
    if said not in SAID:
        return None
    what = WHAT.get(request.GET.get("what", ""), "Action")
    code = request.GET.get("code", "")
    note = CODES.get(code, "") if said == "err" else (CODES.get(code, "") if code == "same" else "")
    return {"kind": "ok" if said == "ok" else ("warn" if said == "err" else "n"), "text": f"{what}: {SAID[said].lower()}{' · ' + note if note else ''}"}


def _console(request, template: str, page: str, title: str, charts: dict | None = None, **context):
    context.update(
        console_user=_user(request),
        console_next=_back(request),
        act_url=settings.PULSE_ADMIN_ORIGIN + ACT_PATH,
        banner=_banner(request),
    )
    return _render(request, template, page, title, charts, **context)


def _today_start():
    return timezone.now().astimezone(TZ).replace(hour=0, minute=0, second=0, microsecond=0)


def _readonly_orm():
    """Run the ORM-based ad report inside a read-only transaction, the same way the Ad groups page does."""
    cm = transaction.atomic()
    cm.__enter__()
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
    return cm


# ---------------------------------------------------------------- overview


def _switches() -> list[dict]:
    st = one("select stopped from outreach_outreachstate order by id limit 1") or {}
    se = one("select sending_enabled, groups_enabled, groups_paused_until from outreach_outreachsettings order by id limit 1") or {}
    hs = one("select feed_posts_on from home_homesettings order by id limit 1") or {}
    ad = one("select enabled, paused_until, account_stop_until, stop_reason from adminyar_adlanestate order by id limit 1") or {}
    now = timezone.now()
    out = []
    stopped = bool(st.get("stopped"))
    out.append({"key": "outreach", "label": "All outreach", "on": not stopped, "note": "stopped for everyone" if stopped else ""})
    sending = se.get("sending_enabled")
    out.append({"key": "dms", "label": "Direct messages", "on": sending is not False, "default": sending is None, "note": "default from the server" if sending is None else ""})
    groups_on = se.get("groups_enabled", True)
    until = se.get("groups_paused_until")
    gnote = f"paused until {_local(until)}" if until and until > now else ""
    out.append({"key": "groups", "label": "Groups and search", "on": bool(groups_on), "note": gnote})
    out.append({"key": "posts", "label": "Home posts", "on": bool(hs.get("feed_posts_on"))})
    anote = ""
    if ad.get("paused_until") and ad["paused_until"] > now:
        anote = f"paused until {_local(ad['paused_until'])}"
    elif ad.get("account_stop_until") and ad["account_stop_until"] > now:
        anote = f"monis stopped until {_local(ad['account_stop_until'])}"
    out.append({"key": "ads", "label": "Ad groups", "on": bool(ad.get("enabled")), "note": anote})
    return out


def _attention(now) -> list[dict]:
    items = []
    for a in rows("select name, enabled, session_ok, paused_until, pause_reason from outreach_outreachaccount order by name"):
        label = people.account_label(a["name"])
        link = f"{CONSOLE}agents/{a['name']}/"
        if not a["session_ok"]:
            items.append({"label": f"{label} is logged out", "detail": "needs a new Telegram login", "link": link})
        elif a["paused_until"] and a["paused_until"] > now:
            items.append({"label": f"{label} paused until {_local(a['paused_until'])}", "detail": a["pause_reason"], "link": link})
        elif not a["enabled"]:
            items.append({"label": f"{label} is off", "detail": "", "link": link})
    held = value("select count(*) from outreach_outreachmessage where status = 'HELD'")
    if held:
        items.append({"label": f"{held} messages held", "detail": "waiting for a person", "link": f"{CONSOLE}messages/?status=HELD"})
    waiting = value(
        "select count(*) from outreach_outreachconversation where state <> 'stopped' and last_inbound_at is not null "
        "and (last_outbound_at is null or last_inbound_at > last_outbound_at)"
    )
    if waiting:
        items.append({"label": f"{waiting} chats wait for an answer", "detail": "", "link": "/admin/pulse/outreach/agent/"})
    asked = value("select count(*) from outreach_outreachgroup where state = 'asked_admin'")
    if asked:
        items.append({"label": f"{asked} groups waiting for their admin", "detail": "", "link": f"{CONSOLE}groups/?type=outside&state=asked_admin"})
    stopped_ads = value("select count(*) from adminyar_targetgroup where ad_allowed and ad_status = 'stopped'")
    if stopped_ads:
        items.append({"label": f"{stopped_ads} ad groups stopped", "detail": "", "link": f"{CONSOLE}groups/?type=ad"})
    failed = value("select count(*) from home_homefeedpost where status in ('failed','rejected') and created_at >= %s", [now - timedelta(hours=48)])
    if failed:
        items.append({"label": f"{failed} home posts failed or rejected in 48 h", "detail": "", "link": f"{CONSOLE}posts/?status=failed"})
    return items


@staff_only
def overview(request):
    now = timezone.now()
    t0 = _today_start()
    d7 = t0 - timedelta(days=6)
    dm = one(
        """
        select count(*) filter (where sent_at >= %(t0)s) sent_t, count(*) filter (where sent_at >= %(d7)s) sent_w,
               count(*) filter (where replied_at >= %(t0)s) rep_t, count(*) filter (where replied_at >= %(d7)s) rep_w,
               count(*) filter (where member_at >= %(t0)s) join_t, count(*) filter (where member_at >= %(d7)s) join_w,
               count(*) filter (where opened_at >= %(t0)s) open_t, count(*) filter (where opened_at >= %(d7)s) open_w
        from outreach_outreachmessage
        where sent_at >= %(d7)s or replied_at >= %(d7)s or member_at >= %(d7)s or opened_at >= %(d7)s
        """,
        {"t0": t0, "d7": d7},
    ) or {}
    posts = one(
        """
        select (select count(*) from home_homefeedpost where sent_at >= %(t0)s) home_t, (select count(*) from home_homefeedpost where sent_at >= %(d7)s) home_w,
               (select count(*) from adminyar_adforward where status = 'sent' and done_at >= %(t0)s) ad_t, (select count(*) from adminyar_adforward where status = 'sent' and done_at >= %(d7)s) ad_w,
               (select count(*) from outreach_outreachgroupaction where kind in ('post','reply') and status = 'done' and done_at >= %(t0)s) grp_t,
               (select count(*) from outreach_outreachgroupaction where kind in ('post','reply') and status = 'done' and done_at >= %(d7)s) grp_w
        """,
        {"t0": t0, "d7": d7},
    ) or {}
    tiles = [
        ("Messages sent", dm.get("sent_t", 0), dm.get("sent_w", 0), f"{CONSOLE}messages/?status=SENT"),
        ("Replies", dm.get("rep_t", 0), dm.get("rep_w", 0), "/admin/pulse/outreach/agent/?metric=replied"),
        ("Joins", dm.get("join_t", 0), dm.get("join_w", 0), "/admin/pulse/outreach/agent/?metric=joined"),
        ("Entries", dm.get("open_t", 0), dm.get("open_w", 0), "/admin/pulse/outreach/agent/?metric=opened"),
        ("Home posts", posts.get("home_t", 0), posts.get("home_w", 0), f"{CONSOLE}posts/"),
        ("Ad forwards", posts.get("ad_t", 0), posts.get("ad_w", 0), f"{CONSOLE}posts/"),
        ("Group posts", posts.get("grp_t", 0), posts.get("grp_w", 0), f"{CONSOLE}groups/?type=outside"),
    ]
    return _console(request, "console_overview.html", "console", "Outreach", tiles=tiles, switches=_switches(), attention=_attention(now), range_default="7")


# ---------------------------------------------------------------- agents


def _status(a: dict, now) -> tuple[str, str]:
    if not a["session_ok"]:
        return "Logged out", "warn"
    if not a["enabled"]:
        return "Off", "n"
    if a["paused_until"] and a["paused_until"] > now:
        reason = (a["pause_reason"] or "").lower()
        limited = any(word in reason for word in ("flood", "limit", "peer"))
        return f"{'Limited' if limited else 'Paused'} until {_local(a['paused_until'])}", "warn"
    return "On", "ok"


def _jobs(a: dict) -> str:
    return ", ".join(name for flag, name in ((a["jf"], "first messages"), (a["jr"], "replies"), (a["jg"], "groups")) if flag) or "none"


ACCOUNT_SQL = """
select a.id, a.name, a.enabled, a.session_ok, a.paused_until, a.pause_reason, a.daily_limit, a.hourly_limit, a.min_gap_minutes,
       a.first_daily_cap, a.fresh_hours, a.flood_hold_next_morning hold, a.job_first_messages jf, a.job_replies jr, a.job_groups jg,
       (select count(*) from outreach_outreachmessage m where m.account_id = a.id and m.sent_at >= %(t0)s) sent_today,
       (select count(*) from outreach_outreachmessage m where m.account_id = a.id and m.sent_at >= %(t0)s and m.conversation_id is null) first_today,
       (select e.code || ' · ' || e.detail from outreach_outreachaccountevent e where e.account_id = a.id order by e.created_at desc, e.id desc limit 1) last_event,
       (select e.created_at from outreach_outreachaccountevent e where e.account_id = a.id order by e.created_at desc, e.id desc limit 1) last_event_at
from outreach_outreachaccount a %(where)s order by a.name
"""


def _accounts(name: str = "") -> list[dict]:
    now = timezone.now()
    sql = ACCOUNT_SQL % {"t0": "%(t0)s", "where": "where a.name = %(name)s" if name else ""}
    found = rows(sql, {"t0": _today_start(), "name": name})
    for a in found:
        a["label"] = people.account_label(a["name"])
        a["status"], a["tone"] = _status(a, now)
        a["jobs"] = _jobs(a)
        a["event"] = _clip(a["last_event"], 90) if a["last_event"] else "—"
        a["event_local"] = _local(a["last_event_at"]) if a["last_event_at"] else ""
    return found


@staff_only
def agents(request):
    scout = sources_page.scout_state() if sources_page.has_tables() else None
    return _console(request, "console_agents.html", "console_agents", "Agents", accounts=_accounts(), scout=scout, scout_settings=_scout_settings(scout))


SCOUT_LABELS = {
    "scout_trials_per_day": "New trials a day",
    "scout_max_trials": "Trials at once",
    "scout_trial_review_pct": "Trial share of review calls %",
    "scout_joins_per_day": "Joins a day per reader",
    "scout_judge_tokens_per_day": "Judge tokens a day",
    "scout_trial_days": "Trial days",
    "scout_keep_per_week": "Keep at listings a week",
    "scout_max_reject_pct": "Keep below reject %",
    "scout_dead_days": "Off after days without posts",
    "scout_recheck_days": "Recheck off after days",
}


def _scout_settings(scout):
    if not scout:
        return []
    from outreach.console import SCOUT_SETTINGS

    return [(key, SCOUT_LABELS[key], scout["row"].get(key), low, high) for key, (low, high) in SCOUT_SETTINGS.items()]


@staff_only
def agent_detail(request, name: str):
    found = _accounts(name)
    if not found:
        raise Http404("No such account")
    a = found[0]
    now = timezone.now()
    w = Window(request, "14")
    days = [date.fromisoformat(d) for d in w.day_list(14)]
    since = datetime.combine(days[0], datetime.min.time(), tzinfo=TZ)
    per_day = {"sent": {}, "replied": {}}
    for column, key in (("sent_at", "sent"), ("replied_at", "replied")):
        for r in rows(
            f"select ({column} at time zone 'America/Toronto')::date d, count(*) n from outreach_outreachmessage "
            f"where account_id = %s and {column} >= %s and {column} < %s group by 1",
            [a["id"], since, w.end],
        ):
            per_day[key][r["d"]] = r["n"]
    charts = {
        "daily": {
            "type": "bars",
            "x": [d.isoformat() for d in days],
            "series": [
                {"name": "Sent", "data": [per_day["sent"].get(d, 0) for d in days]},
                {"name": "Replied", "data": [per_day["replied"].get(d, 0) for d in days]},
            ],
        }
    }
    events = rows(
        "select e.created_at, e.code, e.actor, e.detail from outreach_outreachaccountevent e where e.account_id = %s and e.created_at >= %s and e.created_at < %s "
        "order by e.created_at desc, e.id desc limit 200",
        [a["id"], w.start, w.end],
    )
    for e in events:
        e["local"] = _local(e["created_at"])
    messages = rows(
        """
        select m.id, m.kind, m.recipient_username username, m.status, m.error_code, m.text, coalesce(m.sent_at, m.updated_at) at, m.replied_at,
               (select c.id from outreach_outreachconversation c where c.telegram_user_id = m.recipient_telegram_id limit 1) chat_id
        from outreach_outreachmessage m where m.account_id = %s and coalesce(m.sent_at, m.updated_at) >= %s and coalesce(m.sent_at, m.updated_at) < %s
        order by coalesce(m.sent_at, m.updated_at) desc, m.id desc limit 100
        """,
        [a["id"], w.start, w.end],
    )
    for m in messages:
        m["local"], m["text"], m["replied"] = _local(m["at"]), _clip(m["text"], 120), _local(m["replied_at"]) if m["replied_at"] else ""
    chats = rows(
        """
        select c.id, c.username, c.state, c.last_inbound_at, c.last_outbound_at
        from outreach_outreachconversation c where c.account_id = %s and c.state <> 'stopped'
        order by coalesce(c.last_inbound_at, c.created_at) desc limit 30
        """,
        [a["id"]],
    )
    for c in chats:
        c["local"] = _local(c["last_inbound_at"]) if c["last_inbound_at"] else ""
        c["waiting"] = bool(c["last_inbound_at"] and (not c["last_outbound_at"] or c["last_inbound_at"] > c["last_outbound_at"]))
    toggles = [("enabled", "Account on", a["enabled"]), ("job_first_messages", "First messages", a["jf"]), ("job_replies", "Replies", a["jr"]), ("job_groups", "Groups", a["jg"]), ("flood_hold_next_morning", "Hold next morning after a flood", a["hold"])]
    caps = [("daily_limit", "Daily limit", a["daily_limit"]), ("hourly_limit", "Hourly limit", a["hourly_limit"]), ("min_gap_minutes", "Minutes between messages", a["min_gap_minutes"]), ("first_daily_cap", "First messages a day", a["first_daily_cap"]), ("fresh_hours", "Fresh hours", a["fresh_hours"])]
    paused = bool(a["paused_until"] and a["paused_until"] > now) or bool(a["pause_reason"])
    from pulse import activity_pages  # imports this module

    history = activity_pages.agent_history(a["name"], w)
    return _console(request, "console_agent.html", "console_agent", a["label"], charts, a=a, events=events, messages=messages, chats=chats, toggles=toggles, caps=caps,
                    paused=paused, job_fields=JOB_FIELDS, history=history, range_default="14")


# ---------------------------------------------------------------- messages

MSG_STATUSES = ("QUEUED", "HELD", "SENDING", "SENT", "FAILED", "SKIPPED")

MESSAGE_SQL = """
select m.id, a.name account, m.recipient_username username, m.kind, m.city, m.status, m.error_code, m.error_detail, m.text,
       m.created_at, m.sent_at, m.replied_at, coalesce(m.sent_at, m.updated_at) at,
       (select c.id from outreach_outreachconversation c where c.telegram_user_id = m.recipient_telegram_id limit 1) chat_id,
       (select c.state from outreach_outreachconversation c where c.telegram_user_id = m.recipient_telegram_id limit 1) chat_state
from outreach_outreachmessage m join outreach_outreachaccount a on a.id = m.account_id
where (%(status)s = '' or m.status = %(status)s) and (%(acct)s = '' or a.name = %(acct)s)
  and (m.status in ('QUEUED', 'HELD', 'SENDING') or (coalesce(m.sent_at, m.updated_at) >= %(since)s and coalesce(m.sent_at, m.updated_at) < %(until)s))
order by (m.status in ('QUEUED', 'HELD', 'SENDING')) desc, coalesce(m.sent_at, m.updated_at) desc, m.id desc limit %(limit)s
"""


@staff_only
def messages(request):
    w = Window(request)
    status = request.GET.get("status", "")
    status = status if status in MSG_STATUSES else ""
    acct = request.GET.get("account", "")
    names = [r["name"] for r in rows("select name from outreach_outreachaccount order by name")]
    acct = acct if acct in names else ""
    found = rows(MESSAGE_SQL, {"status": status, "acct": acct, "since": w.start, "until": w.end, "limit": LIMIT})
    for m in found:
        m["label"] = people.account_label(m["account"])
        m["local"] = _local(m["at"])
        m["replied"] = _local(m["replied_at"]) if m["replied_at"] else ""
        m["reason"] = _clip(m["error_code"] + (f" · {m['error_detail']}" if m["error_detail"] else ""), 140) if m["error_code"] else ""
        m["text"] = _clip(m["text"], 160)
        m["can_send"] = m["status"] in ("HELD", "SKIPPED") and m["error_code"] != "opted_out"
    counts = {r["status"]: r["n"] for r in rows("select status, count(*) n from outreach_outreachmessage where status in ('QUEUED','HELD','SENDING') group by 1")}
    keep = {k: v for k, v in request.GET.items() if k in {"account", "r", "from", "to"}}

    def link(**kw):
        merged = {**keep, **kw}
        return "?" + urlencode({k: v for k, v in merged.items() if v})

    chips = [("", "All", None, link(status=""), status == "")] + [(s, s.title(), counts.get(s), link(status=s), status == s) for s in MSG_STATUSES]
    accounts = [(n, people.account_label(n), link(account=n), acct == n) for n in names]
    return _console(request, "console_messages.html", "console_messages", "Messages", rows=found, chips=chips, accounts=accounts, all_accounts_link=link(account=""), account=acct, capped=len(found) >= LIMIT, limit=LIMIT)


# ---------------------------------------------------------------- groups


def _stayed(row: dict) -> str:
    seen = row["alive24"] + row["gone24"]
    return f"{round(100 * row['alive24'] / seen)}%" if seen else "—"


@staff_only
def groups(request):
    w = Window(request, "30")
    kind = request.GET.get("type", "")
    kind = kind if kind in ("outside", "ad") else ""
    state = request.GET.get("state", "")
    state = state if state in group_agent.STATES else ""
    history = request.GET.get("history", "")
    scout = {key: request.GET.get(key, "")[:40] for key in ("city", "topic", "found_by")}
    outside, ad, history_rows, history_name = [], [], [], ""
    if kind in ("", "outside"):
        outside = group_agent.group_rows(w.start, w.end, state, scout["city"], scout["topic"], scout["found_by"])
        for g in outside:
            g["stayed"] = _stayed(g)
            g["last_post_local"] = _local(g["last_post_at"]) if g["last_post_at"] else "—"
            g["label"] = people.account_label(g["account"]) if g["account"] else "—"
    ad_not_allowed = []
    if kind in ("", "ad"):
        cm = _readonly_orm()
        try:
            now = timezone.now()
            ad = report.group_rows(now)
            yields = yieldviews.group_yield(now)
        finally:
            cm.__exit__(None, None, None)
        for g in ad:
            g.last_local = _local(g.last_at) if g.last_at else "—"
            g.yield_row = yields.get(g.group.pk)
        ad_not_allowed = rows(
            """
            select g.id, g.username, g.title, c.username channel from adminyar_targetgroup g left join home_homechannel c on c.id = g.channel_id
            where not g.ad_allowed order by g.id desc limit 40
            """
        )
    if history.isdigit():
        history_rows = group_agent.event_rows(w.start, w.end, int(history))
        history_name = history_rows[0]["name"] if history_rows else ""
    def link(**kw):
        merged = {"type": kind, "state": state, **scout, **kw}
        return "?" + urlencode({k: v for k, v in merged.items() if v})

    types = [("", "All", link(type="", state="")), ("outside", "Outside groups", link(type="outside")), ("ad", "Ad groups", link(type="ad", state=""))]
    types = [(key, label, href, key == kind) for key, label, href in types]
    counts = group_agent.state_counts()
    state_chips = [("", "Any state", None, link(state=""), state == "")] + [(s, s.replace("_", " ").title(), counts.get(s, 0), link(state=s, type="outside"), state == s) for s in group_agent.STATES]
    return _console(
        request, "console_groups.html", "console_groups", "Groups",
        types=types, state_chips=state_chips, kind=kind, outside=outside, ad=ad, ad_not_allowed=ad_not_allowed, history_rows=history_rows, history_name=history_name,
        switch=group_agent.switch_state(), range_default="30", filters=[(key, label, [(v, v == scout[key]) for v in group_agent.filter_options()[key]]) for key, label in (('city', 'City'), ('topic', 'Topic'), ('found_by', 'Found by'))],
    )


# ---------------------------------------------------------------- sources


@staff_only
def sources(request):
    city = request.GET.get("city", "")
    state = request.GET.get("state", "")
    history = request.GET.get("history", "")
    ready = sources_page.has_tables()
    if not ready:
        return _console(request, "console_sources.html", "console_sources", "Sources", ready=False)
    scout = sources_page.scout_state()
    counts = sources_page.state_counts()

    def link(**kw):
        merged = {"city": city, "state": state, **kw}
        return "?" + urlencode({k: v for k, v in merged.items() if v})

    from outreach.scout import cities

    city_chips = [("", "All cities", link(city=""), city == "")] + [(c, c, link(city=c), city == c) for c in cities.CITIES]
    state_chips = [("", "Any state", None, link(state=""), state == "")] + [(st, st.title(), counts.get(st, 0), link(state=st), state == st) for st in sources_page.STATES]
    return _console(
        request, "console_sources.html", "console_sources", "Sources",
        ready=True, scout=scout, city_rows=sources_page.city_rows(), funnel=sources_page.funnel(), source_rows=sources_page.source_rows(city, state),
        city_chips=city_chips, state_chips=state_chips, history_rows=sources_page.event_rows(int(history)) if history.isdigit() else sources_page.event_rows(0),
        history_id=int(history) if history.isdigit() else 0,
    )


# ---------------------------------------------------------------- posts

HOME_SQL = """
select p.id, p.kind, c.username channel, coalesce(p.version_override, p.version) version, p.status, p.error, p.created_at, p.send_after, p.sent_at, p.views
from home_homefeedpost p join home_homechannel c on c.id = p.channel_id
where p.created_at >= %(since)s and p.created_at < %(until)s and (%(status)s = '' or p.status = %(status)s)
order by p.created_at desc, p.id desc limit %(limit)s
"""
FORWARD_SQL = """
select f.id, g.username group_username, g.title group_title, c.username channel, f.kind, f.status, f.error, f.due_at, f.done_at, l.views_24h, l.alive,
  v.vb, v.v1, v.v6, v.v24, v.v72
from adminyar_adforward f join adminyar_targetgroup g on g.id = f.group_id join home_homechannel c on c.id = f.channel_id
left join adminyar_forwardlog l on l.id = f.forward_id
left join (select ad_forward_id, max(views) filter (where stage = 'before') vb, max(views) filter (where stage = '1h') v1, max(views) filter (where stage = '6h') v6,
                  max(views) filter (where stage = '24h') v24, max(views) filter (where stage = '72h') v72
           from adminyar_adforwardview group by 1) v on v.ad_forward_id = f.id
order by f.due_at desc, f.id desc limit 40
"""


@staff_only
def posts(request):
    w = Window(request)
    status = request.GET.get("status", "")
    status = status if status in [v for v, _ in FeedPostStatus.choices] else ""
    home = rows(HOME_SQL, {"since": w.start, "until": w.end, "status": status, "limit": LIMIT})
    for p in home:
        p["created"], p["due"], p["sent"] = _local(p["created_at"]), _local(p["send_after"]), _local(p["sent_at"])
        p["closed"] = p["status"] in ("rejected", "failed", "expired")
        p["open"] = p["status"] in ("draft", "approved")
    counts = {r["status"]: r["n"] for r in rows("select status, count(*) n from home_homefeedpost where created_at >= %s and created_at < %s group by 1", w.sql_bounds())}
    keep = {k: v for k, v in request.GET.items() if k in {"r", "from", "to"}}
    def link(**kw):
        return "?" + urlencode({**keep, **kw})

    chips = [("", "All", sum(counts.values()), link(), status == "")] + [(key, label.split(",")[0].split(":")[0], counts.get(key, 0), link(status=key), status == key) for key, label in FeedPostStatus.choices]
    forwards = rows(FORWARD_SQL)
    for f in forwards:
        f["due"], f["done"] = _local(f["due_at"]), _local(f["done_at"]) if f["done_at"] else ""
        f["name"] = f["group_title"] or f["group_username"]
        f["live"] = f["status"] == "pending"
        f["g1"], f["g24"], f["g72"] = (None if f["vb"] is None or f[k] is None else max(f[k] - f["vb"], 0) for k in ("v1", "v24", "v72"))
    cm = _readonly_orm()
    try:
        state = report.state_or_default()
        kinds = report.kind_rows(timezone.now())
        decision = report.decision_text(state)
    finally:
        cm.__exit__(None, None, None)
    ranking = [(sc, [(KIND_LABEL.get(k.kind, k.kind), k) for k in items]) for sc, items in kinds.items()]
    return _console(
        request, "console_posts.html", "console_posts", "Posts",
        home=home, chips=chips, forwards=forwards, ab=ab_numbers(), min_views=stats.MIN_VIEWS, ranking=ranking, decision=decision,
        min_forwards=winner.MIN_FORWARDS, min_days=winner.MIN_DAYS, capped=len(home) >= LIMIT, limit=LIMIT,
    )


__all__ = ["overview", "agents", "agent_detail", "messages", "groups", "posts", "mask"]


# ---------------------------------------------------------------- evaluator


@staff_only
def evaluator(request):
    agent = request.GET.get("agent", "")
    if not evaluator_page.has_tables():
        return _console(request, "console_evaluator.html", "console_evaluator", "Evaluator", ready=False)
    return _console(request, "console_evaluator.html", "console_evaluator", "Evaluator", ready=True, **evaluator_page.context(agent))
